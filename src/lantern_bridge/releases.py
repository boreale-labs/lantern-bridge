# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Homebrew from GitHub: the releases of the repositories the settings name, served as Lantern homebrew.

Each repository is read through GitHub's API, with the ETag of the last answer (a read that says "not modified"
costs no part of the rate limit; without a token GitHub allows 60 reads an hour, with one 5 000). A new release
gives a package: its `.nro` (or `.zip`, or the asset a pattern names), downloaded once, kept under the state
folder by its SHA-256, and described by what GitHub says of the repository and, when the release carries it, a
`lantern.json` asset (the manifest of the project: its id, name, kind, summary…). A zip's own manifest, the list
of the files it writes (SPEC.md § 8.2), is read from the archive.

Only public repositories are read, only addresses of GitHub are called, and an asset bigger than `MAX_ASSET` is
refused. What was served is kept in `homebrew/state.json` (`schema` 1; a file of a newer schema is read as
absent and never written over), so a reload or a restart serves it again without a download.

A project that a homebrew source knows keeps what the source says of its risks, however it is followed: its texts
start with them, and a grave one that nobody accepted takes it off the offer until a person does.

A name of GitHub is not an identity. The numbers GitHub gives the repository and its owner are kept from the first
read: when they change (the repository was created again under the same name, or given to someone else), what is
served stays until a person accepts the change. The same holds for the Lantern id of the homebrew. A renamed
repository of the same owner is followed where GitHub sends, and said. A file is compared with the size and the
digest GitHub announces, and read again when it was replaced under the same tag and name.

The version served before the current one is kept, only one, so that an operator can go back to it. Going back holds
the repository there, and nothing new is taken until it is followed again: the two versions only change places, each
time with a later build, so that the consoles see it. A version a grave risk took off the offer is never kept to be
gone back to.

A repository the settings say to `approve` waits for a person: a new version is read, checked and kept beside the one
served, which stays, until somebody accepts it. The first version read, when nothing is served, is not waiting.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from lantern.models import Homebrew
from lantern.server.files import FileRef
from lantern.server.library import MemoryLibrary, make_package

from lantern_bridge.homebrew_sources import LASTING, Known, risks_text, warning_of
from lantern_bridge.open_source import GRAVE, Risk, weight

log = logging.getLogger("lantern_bridge.releases")

SCHEMA = 1
API = "https://api.github.com"
API_HOST = "api.github.com"
CHECK = 6 * 3600.0  # how often a repository is read again
RETRY = 3600.0  # after a failure
MAX_ASSET = 256 << 20
MAX_MANIFEST = 64 << 10
KINDS = ("app", "game", "port", "emulator", "tool", "overlay", "sysmodule", "theme")
MANIFEST_NAME = "lantern.json"
_REPO = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
_ID = re.compile(r"^[a-z][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)+$")
_HOSTS = ("github.com", "githubusercontent.com")
_OWN_PROJECTS = "boreale-labs"  # the only owner whose lantern.json may take an id under dev.boreale.
_FIELDS = ("name", "kind", "summary", "description", "author", "license", "tags", "genres", "language")
#: What makes one version of a repository: what changes place when an operator goes back.
_VERSION = ("tag", "asset", "size", "sha256", "file", "mark", "manifest_mark", "entry")


#: Why an update is held until a person accepts it: the pages and FIXED say the same sentences.
HELD_REPOSITORY = (
    "The repository is not the one followed until now: it was created again, or changed owner. "
    "The version served stays until you accept it."
)
HELD_ID = "The release gives another id than the one served until now. The version served stays until you accept it."


#: The sentences of this module that say the same thing every time: the pages translate them.
FIXED = frozenset(
    {
        "Only a repository of github.com can be added.",
        "Give a repository as owner/name or its github.com address.",
        "No release was found: is the repository public, and does it have one?",
        "No release was found.",
        "The release has no .nro or .zip asset.",
        "Several assets could be served: name the one to serve.",
        "The asset is empty or bigger than the bridge takes.",
        "The asset is bigger than the bridge takes.",
        "The asset is not on GitHub: it is not downloaded.",
        "Too many redirects for the asset.",
        "lantern.json is too big.",
        "lantern.json is not valid JSON.",
        "GitHub could not be read or the answer was not understood.",
        "The asset is not what GitHub announces: its size or its checksum differs.",
        "lantern.json takes an id that is not this project's.",
        "Too many redirects from GitHub.",
        HELD_REPOSITORY,
        HELD_ID,
    }
)


class ReleaseError(Exception):
    """A repository cannot be served; said in a sentence for the page."""


def parse_repo(text: str) -> str:
    """`owner/name` from that, or from the address of the repository (`https://github.com/owner/name`)."""
    text = text.strip()
    if "://" in text:
        parts = urlsplit(text)
        if parts.scheme != "https" or (parts.hostname or "").lower() not in ("github.com", "www.github.com"):
            raise ReleaseError("Only a repository of github.com can be added.")
        text = parts.path.strip("/")
        segments = text.split("/")
        text = "/".join(segments[:2])
    text = text.removesuffix(".git")
    if not _REPO.match(text):
        raise ReleaseError("Give a repository as owner/name or its github.com address.")
    return text


def _clean(part: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", part.lower()).strip("-_") or "x"


def homebrew_id(repo: str) -> str:
    """A reverse-DNS id (SPEC.md § 8.1) for a repository: `com.github.<owner>.<name>`."""
    owner, name = repo.split("/")
    return f"com.github.{_clean(owner)}.{_clean(name)}"


def own_id(ident: str, repo: str) -> bool:
    """Whether a project may call itself so: not under the name of another GitHub account, nor under ours, nor
    under the names the bridge gives (`local.`)."""
    owner = repo.split("/", maxsplit=1)[0]
    if ident.startswith("com.github."):
        return ident.startswith(f"com.github.{_clean(owner)}.")
    if ident.startswith("dev.boreale."):
        return owner.lower() == _OWN_PROJECTS
    return not ident.startswith("local.")


def mark_of(asset: dict[str, Any] | None) -> str:
    """What changes when a file is replaced under the same name. Not its download count."""
    if asset is None:
        return ""
    return "|".join(str(asset.get(k) or "") for k in ("id", "size", "digest", "updated_at"))


def stamp_of(text: object) -> int:
    """A date of GitHub in seconds, or 0."""
    try:
        return int(datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def _version_of(kept: dict[str, Any]) -> str:
    """The name of a version kept: what its entry says, else its tag."""
    return str((kept.get("entry") or {}).get("version") or kept.get("tag", ""))


def _warned(entry: Homebrew, risks: tuple[Risk, ...]) -> Homebrew:
    """The entry as it is served: its known risks first, in its texts, since it has no field for them."""
    if not risks:
        return entry
    return replace(
        entry,
        summary=warning_of(risks) + (entry.summary or ""),
        description="\n\n".join(filter(None, (risks_text(risks), entry.description))),
    )


def pick_asset(assets: list[dict[str, Any]], pattern: str | None) -> dict[str, Any]:
    """The asset to serve: the one the pattern names, else the only `.nro`, else the only `.zip`."""
    named = [a for a in assets if isinstance(a.get("name"), str) and a.get("state", "uploaded") == "uploaded"]
    if pattern:
        found = [a for a in named if fnmatch.fnmatchcase(a["name"], pattern)]
        what = f"No asset of the release matches {pattern}."
    else:
        found = [a for a in named if a["name"].lower().endswith(".nro")]
        if not found:
            found = [a for a in named if a["name"].lower().endswith(".zip")]
        what = "The release has no .nro or .zip asset."
    if not found:
        raise ReleaseError(what)
    if len(found) > 1:
        raise ReleaseError("Several assets could be served: name the one to serve.")
    return found[0]


def clean_manifest(raw: object) -> dict[str, Any]:
    """The part of a project's `lantern.json` the bridge takes: known fields only, each of its own type."""
    if not isinstance(raw, dict):
        raise ReleaseError("lantern.json is not an object.")
    out: dict[str, Any] = {}
    ident = raw.get("id")
    if ident is not None:
        if not isinstance(ident, str) or not _ID.match(ident) or len(ident) > 128:
            raise ReleaseError("lantern.json: id is a reverse-DNS name such as com.example.tool.")
        out["id"] = ident
    for key in _FIELDS:
        value = raw.get(key)
        if value is None:
            continue
        if key in ("tags", "genres"):
            if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
                raise ReleaseError(f"lantern.json: {key} is a list of words.")
            out[key] = value[:32]
        elif not isinstance(value, str) or not value.strip():
            raise ReleaseError(f"lantern.json: {key} is a text.")
        else:
            out[key] = value.strip()[:2000]
    if out.get("kind") not in (None, *KINDS):
        raise ReleaseError("lantern.json: kind is one of " + ", ".join(KINDS) + ".")
    return out


@dataclass(slots=True)
class Watch:
    """What is known of one repository."""

    repo: str
    etag: str = ""
    tag: str = ""
    asset: str = ""
    size: int = 0
    sha256: str = ""
    checked: float = 0.0
    next: float = 0.0  # when to read it again
    error: str = ""
    entry: dict[str, Any] | None = None  # the Homebrew served, as JSON
    file: str = ""  # its file, under the state folder
    repo_id: int = 0  # GitHub's numbers of the repository and its owner, accepted; 0: not yet known
    owner_id: int = 0
    mark: str = ""  # of the asset served (mark_of)
    manifest_mark: str = ""  # of its lantern.json
    moved: str = ""  # the name GitHub now gives the repository, when it is not the one followed
    archived: bool = False
    pending: str = ""  # what waits for a person: `repository:<repo id>:<owner id>` or `id:<lantern id>`
    allowed_id: str = ""  # an id a person accepted, not yet served
    redo: bool = False  # read the release again even if nothing moved
    known: dict[str, Any] = field(default_factory=dict)  # source -> {"risks": [...], "accepted": [...]}
    accepted_risks: list[str] = field(default_factory=list)  # the grave risks a person accepted here
    since: float = 0.0  # since when it cannot be read or served; 0: it can
    told: bool = False  # whether that was said
    previous: dict[str, Any] = field(default_factory=dict)  # the other version kept (the `_VERSION` fields)
    frozen: bool = False  # an operator went back: nothing new is taken, and `previous` is the newer version
    waiting: dict[str, Any] = field(default_factory=dict)  # a new version (`_VERSION`) a person has not accepted
    pulled: bool = False  # a grave risk nobody accepted took the version served off the offer

    @property
    def blocked(self) -> bool:
        """Whether nothing is offered: a risk holds it, or the version held onto was taken off by one."""
        return bool(self.held) or (self.frozen and self.pulled)

    @property
    def risks(self) -> tuple[Risk, ...]:
        """The risks the homebrew sources know of this project, the gravest first."""
        found: dict[tuple[str, str], Risk] = {}
        for one in self.known.values():
            for said in one.get("risks", []):
                risk = Risk(str(said["kind"]), str(said["what"]), said.get("protect"))
                found[(risk.kind, risk.what)] = risk
        return tuple(sorted(found.values(), key=lambda risk: weight(risk.kind)))

    @property
    def held(self) -> list[str]:
        """The grave risks nobody accepted, here or by choosing it in a source."""
        accepted = {*self.accepted_risks, *(k for one in self.known.values() for k in one.get("accepted", []))}
        return sorted({risk.kind for risk in self.risks} & set(GRAVE) - accepted, key=weight)

    def row(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "tag": self.tag,
            "asset": self.asset,
            "size": self.size,
            "checked": self.checked,
            "error": self.error,
            "served": self.entry is not None and not self.blocked,
            "previous": str(self.previous.get("tag", "")),
            "previous_sha256": str(self.previous.get("sha256", "")),
            "frozen": self.frozen,
            "waiting": "" if self.frozen else _version_of(self.waiting),
            "waiting_sha256": "" if self.frozen else str(self.waiting.get("sha256", "")),
            "risks": [{"kind": r.kind, "what": r.what, "protect": r.protect} for r in self.risks],
            "held": ",".join(self.held),
            "consoles": ((self.entry or {}).get("package") or {}).get("consoles") or [],
            "moved": self.moved,
            "archived": self.archived,
            "pending": self.pending,
            "lasting": self.told,
        }


@dataclass(slots=True)
class Releases:
    """Reads the repositories and serves what they release (one thread, started by the runtime)."""

    state_dir: Path
    library: MemoryLibrary
    repos: list[Any]  # config.HomebrewRepo
    token: str | None = None
    client: httpx.Client | None = None
    clock: Callable[[], float] = time.time
    foreign: Callable[[str], bool] = lambda ident: False  # ids that are another's (the homebrew sources')
    # what the homebrew sources know of a project (`HomebrewSources.risks_of`)
    risks_of: Callable[[set[str], int], tuple[dict[str, Known], set[str]]] = lambda names, number: ({}, set())
    event: Callable[..., None] = lambda *a, **k: None
    watches: dict[str, Watch] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _wake: threading.Event = field(default_factory=threading.Event)
    _newer_schema: bool = False
    _came: list[tuple[str, str]] = field(default_factory=list)  # new versions, said together at the end of a turn
    _waiting: list[tuple[str, str]] = field(default_factory=list)  # those that wait for a person, said likewise
    _extra: dict[str, Any] = field(default_factory=dict)  # what the file holds beside what is known: kept when written
    _extra_rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    folder: Path = field(init=False)

    def __post_init__(self) -> None:
        self.folder = self.state_dir / "homebrew"
        if self.client is None:
            self.client = httpx.Client(
                timeout=30.0,
                follow_redirects=False,
                headers={
                    "User-Agent": "lantern-bridge",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        self._load()

    # -- what is kept -----------------------------------------------------------------------------------

    @property
    def path(self) -> Path:
        return self.folder / "state.json"

    def _load(self) -> None:
        """The watches of an earlier run, served again at once. A file of a newer schema is not read."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict) or not isinstance(data.get("repos"), dict):
            return
        if not isinstance(data.get("schema"), int) or data["schema"] > SCHEMA:
            self._newer_schema = True
            return
        self._extra = {k: v for k, v in data.items() if k not in ("schema", "repos")}
        for repo, row in data["repos"].items():
            if not isinstance(row, dict) or repo not in {r.repo for r in self.repos}:
                continue
            known = {k: row[k] for k in Watch.__slots__ if k in row and k != "repo"}
            self._extra_rows[repo] = {k: v for k, v in row.items() if k not in Watch.__slots__}
            try:
                self.watches[repo] = Watch(repo=repo, **known)
            except TypeError:
                continue
        asked = {r.repo for r in self.repos if r.approve}
        for watch in self.watches.values():
            self._serve(watch)
            if watch.waiting and watch.repo not in asked:
                self.approve(watch.repo, str(watch.waiting.get("sha256", "")))

    def _save(self) -> None:
        if self._newer_schema:
            return  # a file written by a newer bridge is left as it is
        rows = {
            w.repo: {**self._extra_rows.get(w.repo, {}), **{k: getattr(w, k) for k in Watch.__slots__ if k != "repo"}}
            for w in self.watches.values()
        }
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name("state.json.tmp")
            tmp.write_text(json.dumps({**self._extra, "schema": SCHEMA, "repos": rows}), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as error:
            log.warning("the homebrew state could not be written: %s", error.strerror or error)

    def _serve(self, watch: Watch) -> None:
        """Gives the library what is kept of a repository (nothing when its file is gone)."""
        if watch.entry is None or not watch.file or not Path(watch.file).is_file():
            watch.entry, watch.frozen = None, False  # nothing left to hold on to
            return
        try:
            entry = Homebrew.from_json(watch.entry)
            if watch.blocked:
                self._withdraw(entry.id)
                return
            entry = _warned(entry, watch.risks)
            ref = FileRef(watch.file, watch.size, watch.sha256)
            self.library.add_homebrew(entry, {entry.package.file: ref})
        except (ValueError, KeyError, TypeError) as error:
            log.warning("homebrew %s cannot be served: %s", watch.repo, error)
            watch.error = f"It cannot be served: {error}"
            watch.entry = None

    def _withdraw(self, ident: str) -> None:
        remove = getattr(self.library, "remove_homebrew", None)  # the bridge's library has it, the SDK's has not
        if remove is not None:
            remove("switch", ident)

    # -- the risks the homebrew sources know ------------------------------------------------------------

    def _weigh(self, watch: Watch) -> bool:
        """Asks the sources what they know of this project; whether that changed."""
        names = {watch.repo.lower(), watch.moved.lower()} - {""}
        found, unknown = self.risks_of(names, watch.repo_id)
        known = {key: one for key, one in watch.known.items() if key in unknown}
        for key, said in found.items():
            risks = [{"kind": r.kind, "what": r.what, "protect": r.protect} for r in said.risks]
            accepted = sorted(said.accepted)
            if key in unknown:  # part of it was not read: nothing known before is forgotten
                before = known.get(key, {})
                risks += [r for r in before.get("risks", []) if r not in risks]
                accepted = sorted({*accepted, *before.get("accepted", [])})
            known[key] = {"risks": risks, "accepted": accepted}
        was = watch.held
        with self._lock:
            changed = known != watch.known
            watch.known = known
            if watch.held:
                self._pull(watch)
        if not changed:
            return False
        if watch.held and watch.held != was:
            ident = str((watch.entry or {}).get("id") or homebrew_id(watch.repo))
            log.warning("homebrew %s is no longer offered: %s", ident, ", ".join(watch.held))
            self.event("homebrew_held", ident, ", ".join(watch.held))
        return True

    def _pull(self, watch: Watch) -> None:
        """A grave risk holds the repository: the version served is marked, and no older one is kept to be gone
        back to. When an operator holds it on an older one, the newer one stays: following again brings it."""
        watch.pulled = True
        if watch.previous and not watch.frozen:
            gone, watch.previous = str(watch.previous.get("file", "")), {}
            self._forget(gone)

    def _forget(self, *files: str) -> None:
        """Removes the files no repository names any more."""
        named = {
            one
            for w in self.watches.values()
            for one in (w.file, str(w.previous.get("file", "")), str(w.waiting.get("file", "")))
        }
        for one in set(files) - named - {""}:
            Path(one).unlink(missing_ok=True)

    def weigh(self) -> None:
        """Brings what is served in line with what the sources now know."""
        for watch in list(self.watches.values()):
            if self._weigh(watch):
                with self._lock:
                    self._serve(watch)
                    self._save()

    # -- reading GitHub ---------------------------------------------------------------------------------

    def _get(self, url: str, etag: str = "") -> httpx.Response:
        for _ in range(4):
            headers = {"If-None-Match": etag} if etag else {}
            parts = urlsplit(url)
            if self.token and parts.scheme == "https" and parts.hostname == API_HOST:
                headers["Authorization"] = f"Bearer {self.token}"
            reply = self.http.get(url, headers=headers)
            if reply.status_code not in (301, 302, 307, 308):  # a renamed or transferred repository answers 301
                break
            url = urljoin(url, reply.headers.get("location", ""))
            target = urlsplit(url)
            if target.scheme != "https" or target.hostname != API_HOST:
                raise ReleaseError("GitHub could not be read or the answer was not understood.")
        else:
            raise ReleaseError("Too many redirects from GitHub.")
        if reply.status_code in (403, 429) and reply.headers.get("x-ratelimit-remaining") == "0":
            reset = float(reply.headers.get("x-ratelimit-reset", "0") or 0)
            wait = max(60.0, reset - self.clock())
            raise ReleaseError(f"GitHub's rate limit is reached: tried again in {int(wait // 60)} minutes.")
        return reply

    def _download(self, url: str, limit: int) -> bytes:
        """An asset: only addresses of GitHub, at most three redirects, at most `limit` bytes."""
        for _ in range(4):
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
            if parts.scheme != "https" or not any(host == h or host.endswith("." + h) for h in _HOSTS):
                raise ReleaseError("The asset is not on GitHub: it is not downloaded.")
            with self.http.stream("GET", url) as reply:
                if reply.is_redirect:
                    url = str(reply.headers.get("location", ""))
                    continue
                if reply.status_code != 200:
                    raise ReleaseError(f"GitHub answered {reply.status_code} for the asset.")
                data = bytearray()
                for chunk in reply.iter_bytes():
                    data += chunk
                    if len(data) > limit:
                        raise ReleaseError("The asset is bigger than the bridge takes.")
                return bytes(data)
        raise ReleaseError("Too many redirects for the asset.")

    def check(self, repo: Any, *, force: bool = False) -> Watch:
        """Reads one repository now; what went wrong is in `error`, never raised."""
        watch = self.watches.setdefault(repo.repo, Watch(repo=repo.repo))
        now = self.clock()
        try:
            self._read(repo, watch, force)
            watch.error = ""
            watch.next = now + CHECK
        except ReleaseError as error:
            watch.error = str(error)
            watch.next = now + RETRY
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as error:
            log.warning("homebrew %s: %s", repo.repo, error)
            watch.error = "GitHub could not be read or the answer was not understood."
            watch.next = now + RETRY
        watch.checked = now
        self._note_failure(watch, now)
        with self._lock:
            self._save()
        return watch

    def _note_failure(self, watch: Watch, now: float) -> None:
        """Says once that a repository could not be read or served for `LASTING`."""
        if not watch.error:
            watch.since, watch.told = 0.0, False
            return
        watch.since = watch.since or now
        if not watch.told and now - watch.since >= LASTING:
            watch.told = True
            self.event("homebrew_failing", str((watch.entry or {}).get("id") or homebrew_id(watch.repo)))

    def announce(self) -> None:
        """Says the new versions taken since the last time, together so that they make one notice."""
        came, self._came = self._came, []
        for ident, version in came:
            self.event("homebrew_version", ident, version)
        waiting, self._waiting = self._waiting, []
        for ident, version in waiting:
            self.event("homebrew_waiting", ident, version)

    def _read(self, repo: Any, watch: Watch, force: bool) -> None:
        about = self._about(repo.repo)
        self._recognise(repo.repo, watch, about)
        if self._weigh(watch):  # before anything is served, and even when the release did not move
            self._serve(watch)
        if watch.frozen:
            return  # an operator went back: its releases are read again when it is followed again
        url = f"{API}/repos/{repo.repo}/releases" + ("?per_page=10" if repo.prerelease else "/latest")
        reply = self._get(url, "" if force or watch.redo or watch.entry is None else watch.etag)
        if reply.status_code == 304:
            watch.pulled = bool(watch.held)
            return
        if reply.status_code == 404:
            raise ReleaseError("No release was found: is the repository public, and does it have one?")
        if reply.status_code != 200:
            raise ReleaseError(f"GitHub answered {reply.status_code}.")
        body = reply.json()
        if repo.prerelease:
            body = next((r for r in body if isinstance(r, dict) and not r.get("draft")), None)
        if not isinstance(body, dict) or body.get("draft"):
            raise ReleaseError("No release was found.")
        etag = reply.headers.get("etag", "")
        tag = str(body.get("tag_name", ""))
        assets = [a for a in body.get("assets", []) if isinstance(a, dict)]
        asset = pick_asset(assets, repo.asset)
        listed = next((a for a in assets if a.get("name") == MANIFEST_NAME), None)
        same_release = watch.entry is not None and watch.tag == tag and watch.asset == asset["name"]
        if same_release and not force and not watch.redo and self._unchanged(watch, asset, listed):
            watch.etag, watch.mark, watch.manifest_mark = etag, mark_of(asset), mark_of(listed)
            watch.pulled = bool(watch.held)
            self._no_longer_waiting(watch)  # the repository is back to the version served
            return
        kept = (watch.waiting.get("tag"), watch.waiting.get("asset"))
        marks = (watch.waiting.get("mark"), watch.waiting.get("manifest_mark"))
        read_already = kept == (tag, asset["name"]) and marks == (mark_of(asset), mark_of(listed))
        here = Path(str(watch.waiting.get("file", ""))).is_file()
        if repo.approve and read_already and here and not force and not watch.redo:
            watch.etag, watch.pulled = etag, bool(watch.held)  # it waits
            return
        size = int(asset.get("size", 0))
        if not 0 < size <= MAX_ASSET:
            raise ReleaseError("The asset is empty or bigger than the bridge takes.")
        data = self._fetch(asset, MAX_ASSET)
        manifest = self._manifest(listed)
        old_id = str((watch.entry or {}).get("id") or "")
        ident = self._identifier(repo.repo, watch, manifest.get("id"), old_id)
        entry, ref = self._entry(repo, body, asset, data, ident=ident, manifest=manifest, about=about)
        if watch.entry is not None:  # consoles take a later build only, also after somebody went back
            served = int(watch.entry.get("build") or 0)
            if ref.sha256 == watch.sha256:
                entry = replace(entry, build=served if same_release else max(served, entry.build))
            else:
                # a file replaced under the same name has the date of its release: its own date is the later one
                stamp = stamp_of(asset.get("updated_at")) if same_release else entry.build
                entry = replace(entry, build=max(served + 1, stamp))
        with self._lock:
            if self._frozen(watch):
                return  # somebody went back while this was being read
            cached = self._keep(data, ref.sha256)
            another = watch.entry is not None and old_id == entry.id and ref.sha256 != watch.sha256
            if repo.approve and another:
                self._wait(watch, entry, ref, cached, tag=tag, asset=asset, listed=listed)
            else:
                self._take(watch, entry, ref, cached, tag=tag, asset=asset, listed=listed)
            watch.etag = etag

    @staticmethod
    def _frozen(watch: Watch) -> bool:  # asked again: a page may have changed it during the download
        return watch.frozen

    def _wait(
        self,
        watch: Watch,
        entry: Homebrew,
        ref: FileRef,
        cached: Path,
        *,
        tag: str,
        asset: dict[str, Any],
        listed: dict[str, Any] | None,
    ) -> None:
        """Keeps a new version aside until a person accepts it: what is served does not move."""
        said, gone = str(watch.waiting.get("sha256", "")), str(watch.waiting.get("file", ""))
        watch.waiting = {
            "tag": tag,
            "asset": asset["name"],
            "size": ref.size,
            "sha256": ref.sha256,
            "file": str(cached),
            "mark": mark_of(asset),
            "manifest_mark": mark_of(listed),
            "entry": replace(entry, package=replace(entry.package, chunks=None)).to_json(),
        }
        watch.pulled = bool(watch.held)
        watch.redo, watch.allowed_id = False, ""
        self._forget(gone)
        if ref.sha256 != said and not watch.held:
            self._waiting.append((entry.id, entry.version or tag))

    def _no_longer_waiting(self, watch: Watch) -> None:
        with self._lock:
            gone, watch.waiting = str(watch.waiting.get("file", "")), {}
            self._forget(gone)

    def approve(self, repo: str, sha256: str) -> bool:
        """Serves the version that waits, as it was shown (its SHA-256): False when that can no longer be done."""
        with self._lock:
            watch = self.watches.get(repo)
            if watch is None or watch.frozen or watch.held or watch.entry is None:
                return False
            found = watch.waiting
            if not sha256 or found.get("sha256") != sha256 or not Path(str(found.get("file", ""))).is_file():
                return False
            entry = Homebrew.from_json(found["entry"])
            entry = replace(entry, build=max(int(watch.entry.get("build") or 0) + 1, entry.build))
            try:
                ref = FileRef(str(found["file"]), int(found["size"]), sha256)
                self.library.add_homebrew(_warned(entry, watch.risks), {entry.package.file: ref})
            except ValueError as error:  # the version served stays
                watch.error = f"It cannot be served: {error}"
                self._save()
                return False
            old = str(watch.previous.get("file", ""))
            watch.previous = {} if watch.pulled else {k: getattr(watch, k) for k in _VERSION}
            replaced = watch.file
            for key in _VERSION:
                setattr(watch, key, found[key])
            watch.entry = entry.to_json()
            watch.waiting, watch.pulled, watch.error = {}, False, ""
            self._forget(old, replaced)
            self._save()
        return True

    def _take(
        self,
        watch: Watch,
        entry: Homebrew,
        ref: FileRef,
        cached: Path,
        *,
        tag: str,
        asset: dict[str, Any],
        listed: dict[str, Any] | None,
    ) -> None:
        """Serves a release just read, and keeps the version it takes the place of."""
        old_id = str((watch.entry or {}).get("id") or "")
        library_ref = FileRef(str(cached), ref.size, ref.sha256)
        if watch.held:
            self._withdraw(entry.id)
        else:
            try:
                self.library.add_homebrew(_warned(entry, watch.risks), {entry.package.file: library_ref})
            except ValueError as error:  # what the specification forbids: a path outside the roots of the platform…
                raise ReleaseError(f"The library refuses it: {error}") from error
        if old_id and old_id != entry.id:
            self._withdraw(old_id)
        # the first release read of a repository is no news; a held one is said by what holds it
        if watch.entry is not None and ref.sha256 != watch.sha256 and not watch.held:
            self._came.append((entry.id, entry.version or tag))
        old, before = watch.file, str(watch.previous.get("file", ""))
        if old_id != entry.id:  # another id is another homebrew for the consoles: nothing to go back to
            watch.previous = {}
        elif ref.sha256 != watch.sha256:
            keep = not (watch.pulled or watch.held)
            watch.previous = {k: getattr(watch, k) for k in _VERSION} if keep else {}
        watch.pulled = bool(watch.held)
        watch.tag, watch.asset = tag, asset["name"]
        watch.mark, watch.manifest_mark = mark_of(asset), mark_of(listed)
        watch.size, watch.sha256, watch.file = ref.size, ref.sha256, str(cached)
        watch.redo, watch.allowed_id = False, ""
        # its chunk index is said again each time it is served, if it is still known
        watch.entry = replace(entry, package=replace(entry.package, chunks=None)).to_json()
        waited, watch.waiting = str(watch.waiting.get("file", "")), {}
        self._forget(old, before, waited)

    # -- going back ---------------------------------------------------------------------------------------

    def go_back(self, repo: str, sha256: str) -> bool:
        """Serves the version kept from before, as it was shown (its SHA-256), and holds the repository there:
        False when that can no longer be done."""
        with self._lock:
            watch = self.watches.get(repo)
            if watch is None or watch.frozen or watch.held or watch.entry is None:
                return False
            if not sha256 or watch.previous.get("sha256") != sha256:
                return False
            if not Path(str(watch.previous.get("file", ""))).is_file():
                return False
            self._swap(watch)
            watch.frozen = True
            self._save()
        return True

    def follow(self, repo: str) -> bool:
        """Follows the releases of a repository again: the newer version is served at once, then read."""
        with self._lock:
            watch = self.watches.get(repo)
            if watch is None or not watch.frozen:
                return False
            watch.frozen = False
            if Path(str(watch.previous.get("file", ""))).is_file():
                gone = watch.pulled
                self._swap(watch)
                watch.pulled = bool(watch.held)
                if gone or watch.held:  # what a risk took off is not kept
                    old, watch.previous = str(watch.previous.get("file", "")), {}
                    self._forget(old)
            else:
                watch.redo = True
            watch.etag, watch.next = "", 0.0
            self._save()
        self._wake.set()
        return True

    def _swap(self, watch: Watch) -> None:
        """The version served and the one kept change places; the one now served gets a later build."""
        current = {k: getattr(watch, k) for k in _VERSION}
        build = int((watch.entry or {}).get("build") or 0) + 1
        for key in _VERSION:
            if key in watch.previous:
                setattr(watch, key, watch.previous[key])
        watch.entry = {**(watch.entry or {}), "build": build}
        watch.previous = current
        watch.error = ""
        self._serve(watch)

    def _recognise(self, name: str, watch: Watch, about: dict[str, Any]) -> None:
        """Whether this is still the repository followed: held for a person when its numbers changed."""
        owner = about.get("owner")
        repo_id = about.get("id")
        owner_id = owner.get("id") if isinstance(owner, dict) else None
        if not isinstance(repo_id, int) or not isinstance(owner_id, int):
            raise ReleaseError("GitHub could not be read or the answer was not understood.")
        full = str(about.get("full_name") or name)
        watch.moved = full if full.lower() != name.lower() and _REPO.match(full) else ""
        watch.archived = bool(about.get("archived"))
        if watch.repo_id and (watch.repo_id, watch.owner_id) != (repo_id, owner_id):
            watch.pending = f"repository:{repo_id}:{owner_id}"
            raise ReleaseError(HELD_REPOSITORY)
        watch.repo_id, watch.owner_id, watch.pending = repo_id, owner_id, ""

    def _identifier(self, repo: str, watch: Watch, said: str | None, old: str) -> str:
        """The id of what is served: the one served until now, unless a person accepted another."""
        ident = said or old or homebrew_id(repo)
        if ident == old:
            return ident
        theirs = self.foreign(ident) or any(h.id == ident for h in self.library.homebrew(()))
        if theirs or (said and not own_id(said, watch.moved or repo)):
            raise ReleaseError("lantern.json takes an id that is not this project's.")
        if old and ident != watch.allowed_id:
            watch.pending = f"id:{ident}"
            raise ReleaseError(HELD_ID)
        return ident

    def _unchanged(self, watch: Watch, asset: dict[str, Any], manifest: dict[str, Any] | None) -> bool:
        """Whether the files of a release already served are still those. A state written before the marks were
        kept is judged by the size and the digest of the file."""
        if watch.mark:
            return (watch.mark, watch.manifest_mark) == (mark_of(asset), mark_of(manifest))
        digest = str(asset.get("digest") or "")
        same_size = int(asset.get("size", 0)) == watch.size
        return same_size and (not digest.startswith("sha256:") or digest == f"sha256:{watch.sha256}")

    def _fetch(self, asset: dict[str, Any], limit: int) -> bytes:
        """An asset, compared with what GitHub announces of it."""
        data = self._download(str(asset.get("browser_download_url", "")), limit)
        digest = str(asset.get("digest") or "")  # GitHub gives none to the oldest assets
        wrong = digest.startswith("sha256:") and digest != f"sha256:{hashlib.sha256(data).hexdigest()}"
        if wrong or len(data) != int(asset.get("size", 0)):
            raise ReleaseError("The asset is not what GitHub announces: its size or its checksum differs.")
        return data

    def _manifest(self, found: dict[str, Any] | None) -> dict[str, Any]:
        if found is None:
            return {}
        if int(found.get("size", 0)) > MAX_MANIFEST:
            raise ReleaseError("lantern.json is too big.")
        try:
            raw = json.loads(self._fetch(found, MAX_MANIFEST))
        except ValueError as error:
            raise ReleaseError("lantern.json is not valid JSON.") from error
        return clean_manifest(raw)

    def _about(self, repo: str) -> dict[str, Any]:
        """What GitHub says of the repository: its numbers and name, description, licence, topics, owner. Read
        each time, before the releases: nothing is taken from a repository that is not recognised."""
        reply = self._get(f"{API}/repos/{repo}")
        if reply.status_code == 404:
            raise ReleaseError("No release was found: is the repository public, and does it have one?")
        if reply.status_code != 200:
            raise ReleaseError(f"GitHub answered {reply.status_code}.")
        body = reply.json()
        if not isinstance(body, dict):
            raise ReleaseError("GitHub could not be read or the answer was not understood.")
        return body

    def _entry(
        self,
        repo: Any,
        release: dict[str, Any],
        asset: dict[str, Any],
        data: bytes,
        *,
        ident: str,
        manifest: dict[str, Any],
        about: dict[str, Any],
    ) -> tuple[Homebrew, FileRef]:
        name_of_file = str(asset["name"])
        fmt = "nro" if name_of_file.lower().endswith(".nro") else "zip"
        package, ref = make_package(data, fmt, platform="switch", homebrew_id=ident, file_name=name_of_file)
        published = str(release.get("published_at") or release.get("created_at") or "")
        build = stamp_of(published) or int(self.clock())
        licence = (about.get("license") or {}).get("spdx_id") if isinstance(about.get("license"), dict) else None
        topics = [t for t in about.get("topics", []) if isinstance(t, str)][:32] if about.get("topics") else []
        owner = (about.get("owner") or {}).get("login") if isinstance(about.get("owner"), dict) else None
        raw: dict[str, Any] = {
            "schema": 1,
            "id": ident,
            "platform": "switch",
            "kind": manifest.get("kind") or repo.kind or "app",
            "name": manifest.get("name") or repo.repo.split("/")[1],
            "author": manifest.get("author") or owner or repo.repo.split("/")[0],
            "version": str(release.get("tag_name", "")).removeprefix("v") or "0",
            "build": build,
            "source": f"https://github.com/{repo.repo}",
            "summary": manifest.get("summary") or about.get("description"),
            "description": manifest.get("description") or (release.get("body") or None),
            "license": manifest.get("license") or (licence if licence not in (None, "NOASSERTION") else None),
            "tags": manifest.get("tags") or topics or None,
            "genres": manifest.get("genres"),
            "language": manifest.get("language"),
            "updated": published or None,
            "package": package.to_json(),
        }
        entry = Homebrew.from_json({k: v for k, v in raw.items() if v not in (None, "", [])})
        return entry, ref

    def _keep(self, data: bytes, sha256: str) -> Path:
        files = self.folder / "files"
        files.mkdir(parents=True, exist_ok=True)
        target = files / sha256
        if not target.exists():
            tmp = files / f".{sha256}.tmp"
            tmp.write_bytes(data)
            os.replace(tmp, target)
        return target

    # -- the thread -------------------------------------------------------------------------------------

    def wake(self) -> None:
        self._wake.set()

    def recheck(self, repo: str | None = None) -> None:
        """Read again, at once, one repository or all (the ETag is not used: what is there is read afresh)."""
        with self._lock:
            for watch in self.watches.values():
                if repo is None or watch.repo == repo:
                    watch.next = 0.0
                    watch.etag = ""
        self._wake.set()

    def accept(self, repo: str, pending: str) -> bool:
        """A person accepts what was held, as it was shown to them: False when it is no longer that."""
        with self._lock:
            watch = self.watches.get(repo)
            if watch is None or not pending:
                return False
            if watch.held and pending == f"risk:{','.join(watch.held)}":
                watch.accepted_risks = sorted({*watch.accepted_risks, *watch.held})
                watch.pulled = False
                self._serve(watch)
                self._save()
                return True
            if watch.pending != pending:
                return False
            kind, _, value = pending.partition(":")
            if kind == "repository":
                repo_id, _, owner_id = value.partition(":")
                watch.repo_id, watch.owner_id = int(repo_id), int(owner_id)
            else:
                watch.allowed_id = value
            watch.pending, watch.error, watch.etag, watch.redo, watch.next = "", "", "", True, 0.0
            self._save()
        self._wake.set()
        return True

    def renamed(self) -> list[str]:
        """The names GitHub now gives the repositories followed under an older one."""
        return [w.moved for w in list(self.watches.values()) if w.moved]

    def run(self, stop: threading.Event) -> None:
        """Reads each repository when its time comes (and at once when the settings add one)."""
        while not stop.is_set():
            now = self.clock()
            for repo in list(self.repos):
                if stop.is_set():
                    break
                watch = self.watches.get(repo.repo)
                if watch is None or watch.next <= now:
                    self.check(repo)
            self.announce()
            if not stop.is_set():
                self.weigh()
            self._wake.wait(60)
            self._wake.clear()

    def status(self) -> list[dict[str, Any]]:
        """One row per repository of the settings, for the page."""
        return [(self.watches.get(r.repo) or Watch(repo=r.repo)).row() for r in self.repos]

    @property
    def http(self) -> httpx.Client:
        if self.client is None:  # made in __post_init__
            raise RuntimeError("no client")
        return self.client

    def close(self) -> None:
        self.http.close()
