# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a mirror needs to serve on the passes of its origins while they do not answer (SPEC.md § 27.4).

A pass is good for days, so a mirror asks each origin, every minute, for the signed list of what was withdrawn (the
SDK's `Holder` does, and checks a request on a pass). Three things outlive a restart, in ``mirroring-withdrawn.json``
(0600, `schema` 1), written and synced each time something was learnt: that list, the last time the origin gave, and
whether it refused. A mirror that starts again while its origin is down goes on from there; one that never had a list
serves nobody on a pass.

Nothing is taken in clear (L-27.4-1, L-27.4-9): an origin reached over plain http, or a mirror that consoles reach over
plain http, has no holder, but on this machine itself, for trials. Grants go on as they did.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lantern._base import JSONObject
from lantern._files import replace_file
from lantern.offline import Asked, Holder, is_loopback
from lantern.server import ServerRequest
from lantern.signatures import received_uri

log = logging.getLogger("lantern_bridge.mirroring")

FILE = "mirroring-withdrawn.json"
SCHEMA = 1


def in_safety(url: str) -> bool:
    """Whether what goes to this address is read by nobody else: https, or this very machine."""
    parts = urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and is_loopback(parts.hostname))


@dataclass(frozen=True, slots=True)
class Post:
    """What a holder is made of: whose passes it takes, and where the consoles reach this machine for them."""

    uid: str
    key: bytes
    base: str  # with the path of the mirror
    spki: str | None

    def uri(self, target: str, path: str) -> str:
        """The address a console signed. What this machine is called comes from its settings, never from the request:
        one made for another mirror, which would send it on, is not good here. `path`: of the mirror on this machine, in
        the place of which a proxy may have put another."""
        parts = urlsplit(self.base)
        return received_uri(parts.scheme, parts.netloc, parts.path + target[len(path) :])


class Holdings:
    """The holders of a mirror, one for each origin that accepted it. Safe between threads."""

    def __init__(self, state_dir: Path, ask: Callable[[str], Asked]) -> None:
        self.path, self._ask = state_dir / FILE, ask
        self._lock = threading.RLock()
        self._posts: dict[str, tuple[Post, Holder, threading.Event]] = {}  # by source
        self._kept: dict[str, Any] = {}  # by uid
        self._document: dict[str, Any] = {}
        #: Why the file cannot be used (then no pass is taken), or None.
        self.locked: str | None = None
        self._load()

    def _load(self) -> None:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except OSError as error:
            self.locked = type(error).__name__
        except ValueError:  # nothing in it is worth more than what the origins say again within a minute
            log.warning("%s cannot be read: the servers are asked again", self.path.name)
            return
        else:
            schema = document.get("schema") if isinstance(document, dict) else None
            kept = document.get("servers") if isinstance(document, dict) else None
            if schema == SCHEMA and not isinstance(schema, bool) and isinstance(kept, dict):
                self._kept = kept
                self._document = {k: v for k, v in document.items() if k not in ("schema", "servers")}
                return
            self.locked = f"its schema is {schema!r}, this version reads {SCHEMA}"
        log.error("%s is left as it is: %s; no pass is taken here", self.path.name, self.locked)

    def _save(self, uid: str, learnt: JSONObject) -> None:
        with self._lock:
            if not any(post.uid == uid for post, _, _ in self._posts.values()):
                return  # it is no origin any more
            known = self._kept.get(uid)
            self._kept[uid] = {**(known if isinstance(known, dict) else {}), **learnt}
            self._write()

    def _write(self) -> None:
        document = {**self._document, "schema": SCHEMA, "servers": self._kept}
        replace_file(self.path, json.dumps(document).encode())

    def follow(self, wanted: Mapping[str, Post], *, run: bool) -> None:
        """The origins whose passes are taken from now on, by source. `run`: each is asked every minute, whatever the
        load; else at the first request after a minute."""
        if self.locked is not None:
            return
        with self._lock:
            for source, (post, _, stop) in list(self._posts.items()):
                if wanted.get(source) != post:
                    stop.set()
                    del self._posts[source]
            uids = {post.uid for post in wanted.values()}
            if gone := [uid for uid in self._kept if uid not in uids]:
                for uid in gone:
                    del self._kept[uid]
                try:
                    self._write()
                except OSError as error:
                    log.error("%s cannot be written: %s", self.path.name, error.strerror or error)
            for source, post in wanted.items():
                if source in self._posts:
                    continue
                kept = self._kept.get(post.uid)
                holder = Holder(
                    post.uid,
                    post.key,
                    partial(self._ask, source),
                    kept=kept if isinstance(kept, dict) else None,
                    save=partial(self._save, post.uid),
                    spki=post.spki,
                    hosts=(urlsplit(post.base).netloc,),
                )
                stop = threading.Event()
                self._posts[source] = post, holder, stop
                if run:
                    holder.watch(stop)

    def holders(self) -> Iterable[tuple[str, Post, Holder]]:
        with self._lock:
            return [(source, post, holder) for source, (post, holder, _) in self._posts.items()]

    def holder(self, source: str) -> Holder | None:
        with self._lock:
            found = self._posts.get(source)
        return found[1] if found is not None else None

    def why_not(self, request: ServerRequest, sha256: str, path: str) -> tuple[str, str]:
        """(the origin that lets this request have this file, "") or ("", why none does). Raises `NonceCacheFull`."""
        why = "server"
        for source, post, holder in self.holders():
            if post.base.startswith("http:") and not is_loopback(request.remote.removeprefix("::ffff:")):
                why = "plain"
                continue
            try:
                said = holder.why_not(request.method, post.uri(request.raw_target, path), request.headers, sha256)
            except ValueError:
                said = "signature"
            if said is None:
                return source, ""
            why = said
        return "", why

    def now(self) -> int | None:
        """The time of the answers to a pass (L-27.4-3): a console whose clock is wrong signs again with it."""
        return max((holder.now() for _, _, holder in self.holders()), default=None)

    def close(self) -> None:
        with self._lock:
            for _, _, stop in self._posts.values():
                stop.set()
