# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A load test on a big fake library: how long a first scan, the hashing, the catalog and a search take.

    uv run python tools/bench.py [--titles 50000] [--consoles 1500] [--keep] [--json FILE] [--budget FILE]

`--json` writes the figures to a file; `--budget` compares them to a budget file (tools/bench-budget.json) and exits
with 1 when one is over, naming it. The nightly workflow (bench.yml) runs both.

The library is made of tiny files named like real ones (a base game, most with an update, some with a DLC), in a
temporary folder that is removed afterwards. The files are tiny on purpose: the figures are those of the bridge
(index, projection, catalog), not of the disk. Hashing a real library is bound by how fast the volume reads.

Two more figures come from the readers: `packages_s` reads one tiny NSP per title as the bridge indexes it (the facts reader:
ticket, `cnmt.xml` and `nacp.xml`, without a key), and `atlas_s` / `atlas_mib` load a copy of Atlas of 15 000 games and read each one through the lazy
accessor (time, then traced peak memory).

The last ones are those of the API, on the same library and with 1 500 consoles of 1 000 accounts (tools/bench_api.py):
`api_first_ms` is the first list after a start, `api_list_ms` the slowest address, `api_crowded_ms` the slowest one with
eight requests at once, and `api_page_ms` the slowest page of the titles and of the journal read to their end.
"""

from __future__ import annotations

import argparse
import gc
import json
import resource
import shutil
import struct
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

from bench_api import measure, settings

from lantern_bridge.atlas import CACHE_SCHEMA, Atlas
from lantern_bridge.catalog import search
from lantern_bridge.config import Config, FolderSource
from lantern_bridge.package_facts import read as read_package
from lantern_bridge.runtime import Runtime
from lantern_bridge.upstream import BridgeLibrary

UID = "0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a"
WORDS = ("Aurora", "Harbor", "Kite", "Night", "Quest", "Race", "Garden", "Signal", "Lantern", "Orbit", "Maple", "Echo")
ATLAS_GAMES = 15_000  # the games of Atlas the lazy read is measured on
PACKAGE_BODY = b"\0" * 16


def make(root: Path, titles: int) -> int:
    root.mkdir(parents=True, exist_ok=True)
    files = 0
    for n in range(titles):
        base = f"01{n:08X}000000"[:13] + "000"  # a base title id ends with 000
        name = f"{WORDS[n % len(WORDS)]} {WORDS[(n // len(WORDS)) % len(WORDS)]} {n}"
        (root / f"{name} [{base}][v0].nsp").write_bytes(b"b%d" % n)
        files += 1
        if n % 5:  # four titles in five have an update
            (root / f"{name} [{base[:13]}800][v65536].nsp").write_bytes(b"u%d" % n)
            files += 1
        if n % 4 == 0:  # one in four has a DLC
            (root / f"{name} DLC [{int(base[:13], 16) + 1:013X}001][v0].nsp").write_bytes(b"d%d" % n)
            files += 1
    return files


def make_packages(root: Path, titles: int) -> None:
    """One tiny NSP per base title, as a tool such as NSC_Builder writes it: a PFS0 of a 16-byte NCA, a
    ``*.cnmt.xml`` and a ``*.nacp.xml``, which the reader follows without a key."""
    root.mkdir(parents=True, exist_ok=True)
    for n in range(titles):
        base = f"01{n:08X}000000"[:13] + "000"
        name = f"{WORDS[n % len(WORDS)]} {WORDS[(n // len(WORDS)) % len(WORDS)]} {n}"
        cnmt = (
            f"<ContentMeta><Type>Application</Type><Id>0x{base.lower()}</Id><Version>0</Version>"
            "<RequiredDownloadSystemVersion>0</RequiredDownloadSystemVersion>"
            f"<RequiredSystemVersion>{(15 << 26) | (1 << 20)}</RequiredSystemVersion></ContentMeta>"
        ).encode()
        nacp = (
            f"<Application><Title><Language>AmericanEnglish</Language><Name>{name}</Name>"
            "<Publisher>Studio</Publisher></Title><SupportedLanguage>AmericanEnglish</SupportedLanguage>"
            "<DisplayVersion>1.0.0</DisplayVersion></Application>"
        ).encode()
        members = [("a.nca", PACKAGE_BODY), ("a.cnmt.xml", cnmt), ("a.nacp.xml", nacp)]
        strings = b"".join(member.encode() + b"\0" for member, _ in members)
        header = struct.pack("<4sIII", b"PFS0", len(members), len(strings), 0)
        table, offset, at = b"", 0, 0
        for member, body in members:
            table += struct.pack("<QQII", offset, len(body), at, 0)
            offset += len(body)
            at += len(member.encode()) + 1
        blob = header + table + strings + b"".join(body for _, body in members)
        (root / f"{name} [{base}][v0].nsp").write_bytes(blob)


def make_atlas(cache: Path, games: int) -> None:
    """A copy of Atlas's file with `games` games, in the cache's format (what the bridge keeps on disk)."""
    document = {
        "schema": 1,
        "games": {
            f"0100{n:012X}": {
                "name": f"Game {n}",
                "developers": ["Studio"],
                "genres": ["Action"],
                "modes": ["Single player"],
                "release": "2019-05-01",
                "steam": {"app": n, "positive": 900, "negative": 3},
                "themes": ["Fantasy"],
                "keywords": ["bench"],
                "perspectives": ["Third person"],
                "series": [],
            }
            for n in range(games)
        },
    }
    cache.write_text(
        json.dumps({"schema": CACHE_SCHEMA, "atlas": document, "fetched": time.time(), "etag": None, "etag_url": None}),
        encoding="utf-8",
    )


def read_atlas(cache: Path, games: int) -> None:
    """Open the cached copy (no network: a non-default address has no fallback) and read every game once."""
    atlas = Atlas(cache, url="http://127.0.0.1/atlas.json")
    try:
        for n in range(games):
            atlas.get(f"0100{n:012X}")
    finally:
        atlas.close()


def over_budget(figures: dict[str, float], budget_file: Path) -> int:
    """Print each figure against its limit; 1 when one is over (or missing), 0 otherwise."""
    limits: dict[str, float] = json.loads(budget_file.read_text(encoding="utf-8"))["limits"]
    failed = 0
    for name, limit in sorted(limits.items()):
        value = figures.get(name)
        if value is None or value > limit:
            failed += 1
            print(f"OVER BUDGET {name}: {value if value is not None else 'missing'} > {limit}")
        else:
            print(f"within budget {name}: {value:.2f} <= {limit}")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--titles", type=int, default=50_000)
    parser.add_argument("--batch", type=int, default=500, help="files hashed per pass")
    parser.add_argument("--consoles", type=int, default=1_500, help="consoles the lists of the API are read with")
    parser.add_argument("--keep", action="store_true", help="keep the temporary folder")
    parser.add_argument("--json", type=Path, help="write the figures to this file")
    parser.add_argument("--budget", type=Path, help="fail when a figure is over the limits of this file")
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="lantern-bench-"))
    figures: dict[str, float] = {}
    try:
        began = time.perf_counter()
        files = make(work / "games", args.titles)
        print(f"made {files} files for {args.titles} titles in {time.perf_counter() - began:.1f}s")
        config = Config(uid=UID, name="Bench", sources=[FolderSource("games", work / "games")])
        runtime = Runtime(config, work / "state", BridgeLibrary(base="/api/lantern"))
        began = time.perf_counter()
        runtime.cycle(batch=args.batch)  # the first scan plus one batch of hashing
        figures["first_scan_s"] = time.perf_counter() - began
        print(f"first scan + {args.batch} hashed: {figures['first_scan_s']:.1f}s")
        began, passes = time.perf_counter(), 0
        while runtime.index.counts()["pending"]:
            runtime.cycle(batch=args.batch)
            passes += 1
        took = time.perf_counter() - began
        figures["hashing_s"] = took
        print(f"hashing the rest: {took:.1f}s in {passes} passes ({files / took:.0f} files/s, tiny files)")
        began = time.perf_counter()
        runtime.cycle(batch=args.batch)
        figures["quiet_pass_s"] = time.perf_counter() - began
        print(f"a quiet pass (nothing changed): {figures['quiet_pass_s']:.2f}s")
        began = time.perf_counter()
        catalog = runtime.browser.catalog()
        figures["catalog_s"] = time.perf_counter() - began
        print(f"catalog built: {figures['catalog_s']:.2f}s, {len(catalog.titles)} titles")
        # Each timed section starts with a clean collector: a full collection owed by
        # the scan or the catalog (~0.5 s on this heap) would otherwise land in it
        gc.collect()
        for label, kw in (
            ("first page", {}),
            ("search 'harbor'", {"q": "harbor"}),
            ("search by id", {"q": "0100000A"}),
            ("filter DLC", {"kind": "dlc"}),
            ("sort by version", {"sort": "version"}),
            ("page 500", {"page": 500}),
        ):
            began = time.perf_counter()
            page = search(catalog, **kw)  # type: ignore[arg-type]
            ms = (time.perf_counter() - began) * 1000
            figures["slowest_query_ms"] = max(figures.get("slowest_query_ms", 0.0), ms)
            print(f"{label}: {ms:.0f} ms ({page.total} results)")
        packages = work / "packages"
        make_packages(packages, args.titles)
        began = time.perf_counter()
        for path in sorted(packages.iterdir()):
            read_package(path)
        figures["packages_s"] = time.perf_counter() - began
        print(
            f"read {args.titles} packages as the bridge indexes them (ticket, cnmt.xml and nacp.xml, no key): {figures['packages_s']:.2f}s"
        )
        cache = work / "atlas.json"
        make_atlas(cache, ATLAS_GAMES)
        gc.collect()
        began = time.perf_counter()
        read_atlas(cache, ATLAS_GAMES)
        figures["atlas_s"] = time.perf_counter() - began
        print(f"Atlas, {ATLAS_GAMES} games read lazily: {figures['atlas_s']:.2f}s")
        tracemalloc.start()
        try:
            read_atlas(cache, ATLAS_GAMES)
            figures["atlas_mib"] = tracemalloc.get_traced_memory()[1] / 2**20
        finally:
            tracemalloc.stop()
        print(f"Atlas traced peak: {figures['atlas_mib']:.1f} MiB")
        state = work / "state"
        sizes = ", ".join(f"{p.name} {p.stat().st_size / 1e6:.1f} MB" for p in sorted(state.glob("*.sqlite3")))
        print(f"on disk: {sizes}")
        figures["peak_memory_mib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        print(f"peak memory: {figures['peak_memory_mib']:.0f} MiB")
        runtime.stop()
        figures.update(measure(settings(UID, work / "games"), state, [args.consoles])[args.consoles])
        figures["titles"] = float(args.titles)
        if args.json:
            args.json.write_text(json.dumps(figures, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        if args.budget:
            return over_budget(figures, args.budget)
    finally:
        if args.keep:
            print(f"kept {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
