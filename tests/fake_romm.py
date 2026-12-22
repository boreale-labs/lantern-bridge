# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A made-up RomM for the tests, written from what a running one answers (5.5.2): the heartbeat, the platforms, the
paged list of games with their files and sheets, the images it keeps, and the downloads, which look at the number of a
file and never at its name."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import quote

import httpx

TOKEN = "rmm_" + "ab12" * 16
MOMENT = "2026-11-02T10:00:00.250000+00:00"


class FakeRomm:
    """The server's state; `answer` is what it says to a request. A test edits the attributes to misbehave."""

    def __init__(self, files: dict[str, bytes] | None = None, *, token: str | None = TOKEN) -> None:
        self.token = token
        self.version: Any = "5.5.2"
        self.rights = {"platforms.read", "roms.read"}
        self.platforms = [
            {"id": 1, "slug": "switch"},
            {"id": 2, "slug": "switch-2"},
            {"id": 3, "slug": "snes"},
        ]
        self.files: dict[str, bytes] = dict(files or {})
        self.dates: dict[str, str | None] = {}
        self.missing: set[str] = set()  # paths of games gone from the disk
        self.said: dict[str, dict[str, Any]] = {}  # path of a game -> what RomM says of it beside its files
        self.images: dict[str, bytes] = {}  # path under /assets/ -> bytes
        self.first = 10  # the number of the first file: a scan of RomM may number them all again
        self.requests: list[httpx.Request] = []

    def numbers(self) -> dict[int, str]:
        return {self.first + n: path for n, path in enumerate(self.files)}

    def games(self) -> list[dict[str, Any]]:
        """The library as RomM groups it: a file at the top of a platform is a game, and so is a folder."""
        slugs = {"switch": 1, "switch-2": 2, "snes": 3}
        games: dict[str, dict[str, Any]] = {}
        for number, path in self.numbers().items():
            _, slug, top, *_rest = path.split("/")
            whole = f"roms/{slug}/{top}"
            game = games.setdefault(
                whole,
                {
                    "id": len(games) + 1,
                    "platform_id": slugs[slug],
                    "full_path": whole,
                    "missing_from_fs": whole in self.missing,
                    "name": top.split(" [")[0],
                    "fs_name_no_tags": top.split(" [")[0],
                    "is_identified": False,
                    "summary": None,
                    "metadatum": {"genres": [], "age_ratings": [], "player_count": None, "first_release_date": None},
                    "manual_metadata": {},
                    "igdb_metadata": {},
                    "ss_metadata": {},
                    "path_cover_small": "",
                    "path_cover_large": "",
                    "merged_screenshots": [],
                    "updated_at": MOMENT,
                    "title_id": None,
                    "url_cover": "https://covers.example.org/x.png",
                    "files": [],
                    **self.said.get(whole, {}),
                },
            )
            game["files"].append(
                {
                    "id": number,
                    "file_name": path.rsplit("/", 1)[-1],
                    "full_path": path,
                    "file_size_bytes": len(self.files[path]),
                    "last_modified": self.dates.get(path, MOMENT),
                    "missing_from_fs": False,  # RomM says it of the game only
                    "category": "game",
                    "sha1_hash": None,
                }
            )
        return list(games.values())

    def page(self, request: httpx.Request) -> Any:
        query = request.url.params
        found = self.games()
        for key, field in (("platform_ids", "platform_id"), ("rom_ids", "id")):
            if key in query:
                wanted = {int(n) for n in query.get_list(key)}
                found = [g for g in found if g[field] in wanted]
        if query.get("with_provider_metadata") == "false":
            found = [{**g, "igdb_metadata": None, "ss_metadata": None} for g in found]
        if query.get("with_files") != "true":
            found = [{**g, "files": []} for g in found]
        first, limit = int(query.get("offset", 0)), int(query.get("limit", 50))
        return {"items": found[first : first + limit], "total": len(found), "limit": limit, "offset": first}

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/api/heartbeat":
            return httpx.Response(200, json={"SYSTEM": {"VERSION": self.version}})
        if path.startswith("/assets/"):  # RomM serves its images to anyone
            image = self.images.get(path.removeprefix("/"))
            return httpx.Response(404) if image is None else httpx.Response(200, content=image)
        if self.token is not None and request.headers.get("authorization") != f"Bearer {self.token}":
            return httpx.Response(401, json={"detail": "Not authenticated"})
        need = "platforms.read" if path == "/api/platforms" else "roms.read"
        if need not in self.rights:
            return httpx.Response(403, json={"detail": "Forbidden"})
        if path == "/api/platforms":
            return httpx.Response(200, json=self.platforms)
        if path == "/api/roms":
            return httpx.Response(200, json=self.page(request))
        found = re.fullmatch(r"/api/roms/(\d+)/files/content/.+", path)
        file = self.numbers().get(int(found[1])) if found else None
        if file is None:
            return httpx.Response(404, json={"detail": "File not found"})
        return self.download(file, request.headers.get("range"))

    def download(self, path: str, wanted: str | None) -> httpx.Response:
        data = self.files[path]
        name = quote(path.rsplit("/", 1)[-1], safe="")
        headers = {
            "content-type": "application/octet-stream",
            "content-disposition": f"attachment; filename=\"{name}\"; filename*=UTF-8''{name}",
            "last-modified": formatdate(1793613600, usegmt=True),
        }
        if wanted is None:
            return httpx.Response(200, content=data, headers=headers)
        first, _, last = wanted.removeprefix("bytes=").partition("-")
        end = min(int(last) if last else len(data) - 1, len(data) - 1)
        headers["content-range"] = f"bytes {first}-{end}/{len(data)}"
        return httpx.Response(206, content=data[int(first) : end + 1], headers=headers)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.answer))

    @contextmanager
    def served(self) -> Iterator[str]:
        """The same server on a real port, for a bridge that runs in its own process."""
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                reply = fake.answer(httpx.Request("GET", f"http://romm.test{self.path}", headers=dict(self.headers)))
                self.send_response(reply.status_code)
                for key, value in reply.headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(reply.content)

            def log_message(self, *_: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
