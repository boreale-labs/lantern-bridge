# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A homebrew source that is not there: made-up homebrew in the open format, given over a transport of httpx."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from lantern_bridge.config import HomebrewSource
from lantern_bridge.homebrew_sources import HomebrewSources, Shelf
from lantern_bridge.open_source import Fetcher
from lantern_bridge.upstream import BridgeLibrary

SOURCE = "https://homebrew.example.org/source.json"
HOUSE = "192.168.1.20"
#: Where the names of the tests lead: an address of the internet, which nothing here ever calls.
INTERNET = "93.184.216.34"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 24


def nro(name: str = "lamp", console: str = "") -> bytes:
    """A program; `switch2` makes it one that says it is for a Switch 2."""
    head = bytearray(0x200)
    head[0x10:0x14] = b"NRO0"
    if console:
        head[4:8], head[0x80:0x84] = (0x80).to_bytes(4, "little"), b"MOD0"
        head[0x9C:0xA0], head[0xA0:0xA4] = b"OUN0", (2).to_bytes(4, "little")
    return bytes(head) + f"{name} {console}".encode()


def packed(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    return out.getvalue()


def dump(value: object) -> bytes:
    return json.dumps(value).encode()


class Host:
    """The host of a source and of its authors' files. `asked` counts what was asked of it, by address."""

    def __init__(self, url: str = SOURCE, ident: str = "org.example.homebrew", name: str = "Example source") -> None:
        self.url, self.ident, self.name = url, ident, name
        self.base = url.rsplit("/", 1)[0] + "/"
        self.pages: dict[str, bytes] = {}
        self.sheets: dict[str, dict[str, Any]] = {}
        self.texts: dict[str, dict[str, str]] = {}  # language -> English -> its translation
        self.grouped = False  # the texts of the homebrew of a console in one file (`sheet_texts`), not one each
        self.asked: Counter[str] = Counter()
        self.places: dict[str, list[str]] = {}
        self.more: dict[str, Any] = {}  # other fields of source.json
        self.answer: Callable[[httpx.Request, str], httpx.Response | None] = lambda request, address: None

    def app(self, ident: str, data: bytes | None = None, *, console: str = "switch", **fields: Any) -> dict[str, Any]:
        """Adds a homebrew, a `.nro` unless `data` and its `install` say otherwise."""
        body = nro(ident) if data is None else data
        file_name = fields.pop("file_name", f"{ident}.nro")
        install = fields.pop("install", {"how": "file", "to": f"switch/{ident}.nro"})
        version = fields.pop("version", "1.0")
        address = f"https://files.example.org/{ident}/{version}/{file_name}"
        self.pages[address] = body
        file = {
            "console": console,
            "version": version,
            "date": fields.pop("date", "2026-12-01"),
            "name": file_name,
            "url": address,
            "size": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
            "install": install,
        }
        level = fields.pop("level", None)
        sheet = {
            "schema": 1,
            "id": ident,
            "name": ident.replace("-", " ").title(),
            "summary": f"What {ident} does",
            "category": "system",
            "risks": [],
            **({"quality": {"level": level}} if level else {}),
            **fields,
        }
        sheet["files"] = [*fields.get("files", ()), file]
        self.sheets[ident] = sheet
        return sheet

    def publish(self) -> None:
        """Writes the lists and the rest, as the tool of the format does."""
        rows: dict[str, list[dict[str, Any]]] = {}
        for sheet in self.sheets.values():
            raw = dump(sheet)
            self.pages[f"{self.base}app/{sheet['id']}.json"] = raw
            kinds = [risk["kind"] for risk in sheet.get("risks") or ()]
            for file in sheet["files"]:
                line = {
                    "id": sheet["id"],
                    "rev": hashlib.sha256(raw).hexdigest()[:16],
                    "name": sheet["name"],
                    "summary": sheet["summary"],
                    "category": sheet.get("category"),
                    "author": (sheet.get("owner") or {}).get("login"),
                    "icon": ((sheet.get("pictures") or {}).get("icon") or {}).get("file"),
                    "level": (sheet.get("quality") or {}).get("level"),
                    "upkeep": (sheet.get("upkeep") or {}).get("state"),
                    "risk": next((kind for kind in ("brick", "security", "crash") if kind in kinds), None),
                    "installs": bool(file.get("install")),
                    **{key: file.get(key) for key in ("version", "date", "size", "sha256")},
                }
                rows.setdefault(file["console"], []).append({k: v for k, v in line.items() if v is not None})
            for language, known in self.texts.items():
                texts = {"schema": 1, "texts": known}
                if not self.grouped:
                    self.pages[f"{self.base}text/{language}/app/{sheet['id']}.json"] = dump(texts)
        lists = []
        for console, found in rows.items():
            raw = dump({"schema": 1, "console": console, "apps": found})
            name = f"apps-{console}.json"
            self.pages[self.base + name] = raw
            digest = hashlib.sha256(raw).hexdigest()
            lists.append({"console": console, "file": name, "count": len(found), "size": len(raw), "sha256": digest})
            for language, known in self.texts.items():
                said = {one["id"]: known[one["summary"]] for one in found if one["summary"] in known}
                self.pages[f"{self.base}text/{language}/{name}"] = dump({"schema": 1, "summaries": said})
                if self.grouped:
                    self.pages[f"{self.base}text/{language}/sheets-{console}.json"] = dump(
                        {"schema": 1, "texts": known}
                    )
        entry = {
            "schema": 1,
            "id": self.ident,
            "name": self.name,
            "about": "Made-up homebrew",
            "home": "https://homebrew.example.org/",
            "updated": "2026-12-25",
            "lists": lists,
            "sheets": "app/{id}.json",
            **({"languages": sorted(self.texts), "texts": "text/{language}/{file}"} if self.texts else {}),
            **({"sheet_texts": "text/{language}/sheets-{console}.json"} if self.texts and self.grouped else {}),
            **self.more,
        }
        self.pages[self.url] = dump(entry)

    def handle(self, request: httpx.Request) -> httpx.Response:
        address = str(request.url.copy_with(host=request.headers["host"].split(":")[0]))
        self.asked[address] += 1
        if (given := self.answer(request, address)) is not None:
            return given
        page = self.pages.get(address)
        if page is None:
            return httpx.Response(404)
        etag = f'"{hashlib.sha256(page).hexdigest()[:8]}"'
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag})
        return httpx.Response(200, content=page, headers={"etag": etag})

    def resolve(self, host: str, port: int) -> list[str]:
        return self.places.get(host, [INTERNET])

    def fetcher(self) -> Fetcher:
        return Fetcher(resolve=self.resolve, transport=httpx.MockTransport(self.handle))


class Clock:
    """A time the test moves."""

    def __init__(self) -> None:
        self.now = 1_798_000_000.0

    def __call__(self) -> float:
        return self.now


def served(state: Path, host: Host, *configs: HomebrewSource, **more: Any) -> tuple[HomebrewSources, BridgeLibrary]:
    """The service over that host, with a library of its own."""
    library = BridgeLibrary(base="/api/lantern")
    given = configs or (HomebrewSource(host.url),)
    return HomebrewSources(state, library, given, fetcher=host.fetcher(), **more), library


def only(service: HomebrewSources) -> Shelf:
    return next(iter(service.shelves.values()))
