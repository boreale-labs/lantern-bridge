# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A load test of the network side: how much the bridge sends, and how long the others wait, when many consoles download.

    uv run python tools/fleet_bench.py [--tiers 5/2 100/15 2000/150] [--pages 1000] [--json FILE] [--budget FILE]

A tier is `consoles/downloads`: how many consoles are paired, and how many of them download at once. For each one the
script pairs them in a temporary folder, starts the bridge as an operator does (`lantern-bridge serve`), and lets
tools/fleet_client.go (Go 1.22 or newer) play the consoles: signed requests, pieces of 2 MiB over 4 connections. It
prints what went out (MB/s), how long another request waited meanwhile (half of them, 95 % of them), the processor
(100 % is one core) and the memory of the bridge.

`--console` says how fast a console takes the bytes: `switch-wifi`, `switch-wired`, `switch2-wifi`, `switch2-wired` (the
default), a number of MB/s, or `full`, no limit, to find the bridge's own. `--line` is the server's own connection, in
Gb/s, shared by all of them (none by default).

`--cold` takes the big game from a remote shop instead of a folder: every console asks for it at once, and the script
prints how many times the shop had to send each byte (1 is the best there is, and what was still on its way at the end
adds a little). A tier written `150/150 cold` is measured that way alone. `--shop-line` is the shop's connection,
in Gb/s. `--unkept` turns the kept games off: what the shop sends then is what the bridge shares between consoles.

`--disk` slows the disk of the folders down, in MB/s for all the reads together, as a hard disk or a network share does.

`--connections 8,1` gives every other console eight connections and the others one, where they have four each by default:
the script prints the speed of the slowest console, of the one in the middle and of the fastest. `--limit` is the
operator's own limit for all of them together, in Mb/s.

`--waiting N` has N more consoles paired and waiting their turn behind each tier's downloads, as many as may download at
once: the script prints how long they take to be told their place, and how often they ask.

Under each tier comes what the bridge itself says of it (`lantern_bridge.network`): where the time went, and what it
finds holds the downloads back. It takes a tier of a minute or more (`--seconds 60`) to say something of the consoles.

`--pages N` pairs N consoles that share their telemetry, writes what a year of downloads leaves behind, opens the administration pages one by one, and prints how long
each takes and the longest a console waited for an answer meanwhile.

`--json` writes the figures to a file. `--budget` compares them to a budget file (tools/fleet-budget.json) and exits
with 1 when one is out of its limits, naming it: the nightly workflow (bench.yml) does. The client, the bridge and the
file share the machine: the figures compare two versions of the code, they do not promise a speed.
"""

from __future__ import annotations

import argparse
import base64
import http.cookiejar
import json
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from lantern.ed25519 import generate_seed, public_key
from lantern.server.activity import StoredActivity, new_activity_id
from lantern.server.telemetry import TelemetryRecords
from lantern.telemetry import week_of
from lantern.uid import new_uid

from lantern_bridge.admin.presets import PRESETS
from lantern_bridge.app import make_app
from lantern_bridge.config import CachePlan, Config, FolderSource, QueuePlan, Source, TinfoilSource
from lantern_bridge.fleet import census, units
from lantern_bridge.network import _PUT, DAY, HOUR, KEPT, MINUTE, STAGES, Network, Span, judge

HERE = Path(__file__).resolve().parent
TIERS = ("5/2", "25/5", "100/15", "500/50", "2000/150", "5000/400")
#: MB/s of each console: the slowest of its network, its storage and its processor. None was measured by us: they are
#: assumptions inside the ranges people publish (3 to 15 for a Switch on Wi-Fi, 23 to 45 wired; 10 to 50 for a Switch 2
#: on Wi-Fi, 15 to 106 wired). A recent microSD card writes faster than all of them.
CONSOLES = {"switch-wifi": 10.0, "switch-wired": 35.0, "switch2-wifi": 30.0, "switch2-wired": 40.0, "full": 0.0}
GAMES = 300
NETWORKS = 1000  # the most the bridge tells apart
BIG, BIG_NAME = 512, "Big Game [0199999999990000][v0].nsp"  # MiB of the file every console downloads
OPERATOR, PASSWORD = "bench", "correct horse battery staple"
PAGES = (
    "",
    "/maintenance",
    "/accounts",
    "/accounts/probe",
    "/accounts/probe/access?parent=p",  # who looks after an account, searched among them all
    "/devices",
    "/devices?page=2",
    "/devices?kind=quiet",
    "/devices/{console}",
    "/devices/{console}/access",
    "/pairings",
    "/invitations",
    "/requests",
    "/find?q=console",
    "/statistics",
    "/statistics?days=365",
    "/statistics/fleet",
    "/statistics/fleet?days=365",
    "/statistics/games",
    "/statistics/games?days=365",
    "/statistics/play",
    "/statistics/consoles",
    "/statistics/rankings",
    "/statistics/messages",
    "/activity",
    "/activity/traffic",
    "/activity/network",
    "/activity/queue",
    "/messages",
    "/messages/new",
    "/messages/sent",
    "/messages/outbox",
    "/messages/consoles",
    "/library",
    "/library/0100000000000000",  # the page of one game
    "/library/0100000000000000/glance",  # the same game beside the shelf, on a wide screen
    "/library/kept",
    "/library/cleanup",
    "/homebrew",
    "/app-backups",
    "/sources",
    "/bridges",
    "/mirrors",
    "/standby",
    "/tasks",
    "/status",
    "/diagnostic",
    "/config",
    "/connections",
)
#: Those of an account that looks after another.
OWN_PAGES = (
    "/account",
    "/account/games",
    "/account/games?q=game",
    "/account/find?q=game",
    "/account/game?platform=switch&title_id=0100000000000000",
    "/account/family",
    "/account/family/user00000",
    "/account/requests",
    "/account/wishes",
    "/account/upcoming",
    "/account/follows",
    "/account/sent",
    "/account/activity",
    "/account/messages",
    "/account/notifications",
    "/account/telemetry",
    "/account/status",
)
EVERY_PAGE = (*(("/admin", path) for path in PAGES), *(("", path) for path in OWN_PAGES))


def make_games(folder: Path) -> list[str]:
    """Small made-up games; their title ids."""
    folder.mkdir(parents=True)
    ids = [f"01{n:08X}000000"[:13] + "000" for n in range(GAMES)]
    for n, title_id in enumerate(ids):
        (folder / f"Game {n} [{title_id}][v0].nsp").write_bytes(b"g%d" % n)
    return ids


def make_big(path: Path) -> None:
    """The game every console downloads; it differs at each MiB, like a real file."""
    block = random.Random(1).randbytes(1 << 20)
    with path.open("wb") as big:
        for n in range(BIG):
            big.write(n.to_bytes(4, "big") + block[4:])


def share(
    records: TelemetryRecords, user: str, device: str, device_id: str, *, ids: list[str], rnd: random.Random
) -> None:
    """The telemetry of one console: 30 games installed, ten of them played for twelve weeks, and its speeds."""
    today = datetime.now(UTC).date()
    weeks = [week_of(today - timedelta(weeks=back)) for back in range(11, -1, -1)]
    mine = rnd.sample(ids, 30)
    records.put(
        user,
        f"{device}-0123456789abcdef",
        "org.example.shelf",
        {
            "schema": 1,
            "consent": new_uid(),
            "uses": ["view", "statistics", "messages", "rankings", "downloads", "history"],
            "rankings_accounts": 10,
            "history_days": 365,
            "refused": [],
            "app": {"name": "Shelf", "version": rnd.choice(["1.0.0", "1.1.0"])},
            "system": {
                "model": "switch-oled",
                "version": rnd.choice(["22.1.0", "23.0.1"]),
                "custom": {"name": "atmosphere", "version": "1.12.0"},
            },
            "apps": [{"title_id": t, "app_id": t, "type": "base", "version_code": 0} for t in mine],
            "play": {
                "first_week": weeks[0],
                "last_week": weeks[-1],
                "partial": [weeks[-1]],
                "titles": [{"title_id": t, "weeks": dict.fromkeys(weeks, 60)} for t in mine[:10]],
            },
            "transfers": {
                "first_week": weeks[-4],
                "last_week": weeks[-1],
                "groups": [
                    {
                        "link": "wifi",
                        "bars": rnd.randint(1, 3),
                        "storage": "card",
                        "downloads": 9,
                        "rate": rnd.randint(2_000_000, 12_000_000),
                        "slowed_by": {rnd.choice(["network", "storage", "processing"]): 7},
                    }
                ],
            },
        },
        platform="switch",
        device=device,
        device_id=device_id,
    )


def a_year(app: Any, consoles: list[tuple[str, str, str]], *, ids: list[str], rnd: random.Random) -> None:
    """What a year of downloads leaves in the files of the bridge, as long as each is kept. `consoles`: the account,
    the name and the id of each device."""
    runtime = app.state.runtime
    now = datetime.now(UTC)
    end = int(now.timestamp())
    nets = [f"198.{18 + n // 256}.{n % 256}.0/24" for n in range(min(NETWORKS, len(consoles)))]
    rows = []
    # In a day every network takes something; in an hour, one in ten does
    for step, share_of in ((DAY, 1), (HOUR, 10)):
        for at in range((end - KEPT[step]) // step * step + step, end // step * step, step):
            there = nets[at // step % share_of :: share_of]
            rows += [(step, at, "net", net, *Span(sent=1 << 30, requests=9).row()) for net in there]
            for key in (("all", ""), ("source", "games")):
                rows.append((step, at, *key, *Span(sent=len(there) << 30, requests=9, seconds=step).row()))
    runtime.network._write((_PUT, rows))
    days = [(now.date() - timedelta(days=back)).isoformat() for back in range(90)]
    with runtime.history._lock, runtime.history._db as db:
        db.executemany(
            "INSERT OR REPLACE INTO days VALUES (?, ?, 9, ?, 0)",
            [(day, f"device:{id_}", rnd.randint(1, 9) << 28) for day in days for _, _, id_ in consoles],
        )
    for user, device, id_ in consoles:
        for title in rnd.sample(ids, 10):
            at = (now - timedelta(days=rnd.randint(1, 360))).strftime("%Y-%m-%dT%H:%M:%SZ")
            item = StoredActivity(new_activity_id(), user, "download", at, device, id_, "switch", title)
            runtime.diary.add(item, "2000")
    counted = census(units(app.state.admin_pages.lantern.telemetry, "statistics", now))
    for back in range(364, 0, -1):
        runtime.counts.write(now.date() - timedelta(days=back), counted)


def prepare(
    work: Path, consoles: int, *, telemetry: bool, shop: str | None, limit: int = 0, kept: bool = True, turns: int = 0
) -> None:
    """A bridge's folder, as if it had been running: the games hashed, an operator, the consoles paired. What the
    client needs goes to `fleet.json`. `shop`: the address of the remote shop that has the big game instead. `turns`:
    how many may download at once, the others wait."""
    ids = make_games(work / "games")
    sources: list[Source] = [FolderSource("games", work / "games")]
    if shop is None:
        make_big(work / "games" / BIG_NAME)
    else:
        sources.append(TinfoilSource("shop", shop + "/index.json"))
    config = Config(
        uid=new_uid(),
        name="Bench",
        atlas=False,
        announce=False,
        update_check=False,
        sources=sources,
        remote_rate=0,
        cache=CachePlan(enabled=kept),
    )
    if limit:
        config.limits.total_mbps = limit
    if turns:
        config.queue = QueuePlan(mode="fixed", consoles=turns)
    (work / "config.toml").write_text(config.to_toml(), encoding="utf-8")
    app = make_app(config, work, run=False)
    runtime, accounts, store = app.state.runtime, app.state.accounts, app.state.admin
    while runtime.cycle(batch=5000):
        pass
    if store.create(store.setup_code() or "", OPERATOR, PASSWORD, accounts) is not None:
        raise RuntimeError("the operator could not be made")
    accounts.create_user("probe", PRESETS["full"])
    devices, paired, rnd = [], [], random.Random(2)
    for n in range(consoles):
        user, name, seed = f"user{n:05d}", f"console{n:05d}", generate_seed()
        accounts.create_user(user, PRESETS["full"])
        token, device = accounts.issue(user, name, PRESETS["full"], key=public_key(seed))
        devices.append({"token": token, "seed": base64.b64encode(seed).decode()})
        paired.append((user, device.device, device.id))
        if telemetry:
            share(app.state.admin_pages.lantern.telemetry, user, name, device.id, ids=ids, rnd=rnd)
    if telemetry:
        a_year(app, paired, ids=ids, rnd=rnd)
    token, probe = accounts.issue("probe", "Probe", PRESETS["full"])
    people, person = app.state.people, accounts.user("probe")
    if people.use_link(people.make_link(person), password=PASSWORD) is not None:
        raise RuntimeError("the account could not be given its password")
    if devices:
        runtime.family.give(accounts.user("user00000"), person)
    fleet = {
        "probe": token,
        "console": paired[0][2] if paired else probe.id,
        "devices": devices,
    }
    (work / "fleet.json").write_text(json.dumps(fleet), encoding="utf-8")
    runtime.stop()
    accounts.close()
    app.state.webhooks.close()
    app.state.cache.close()


def free_port() -> int:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        return int(free.getsockname()[1])


#: Runs the bridge with a slow disk: `sys.argv[1]` is its speed, in MB/s.
SLOW_DISK = """
import sys, threading, time
from lantern_bridge import sending
from lantern_bridge.__main__ import main
speed, disk, init = float(sys.argv.pop(1)) * 1e6, threading.Lock(), sending._Disk.__init__
def slowed(pieces):
    for data in pieces:
        with disk:
            time.sleep(len(data) / speed)
        yield data
def slow(self, body):
    init(self, body)
    self._pieces = slowed(self._pieces)
sending._Disk.__init__ = slow
sys.exit(main())
"""


class Bridge:
    """The bridge under test, in its own process."""

    def __init__(self, work: Path, disk: float = 0) -> None:
        port = free_port()
        self.base = f"http://127.0.0.1:{port}"
        self.log = (work / "bridge.log").open("wb")
        program = ["-c", SLOW_DISK, str(disk)] if disk else ["-m", "lantern_bridge"]
        command = [*program, "serve", "--config", str(work / "config.toml"), "--port", str(port)]
        self.process = subprocess.Popen([sys.executable, *command], stdout=self.log, stderr=subprocess.STDOUT)
        fleet = json.loads((work / "fleet.json").read_text(encoding="utf-8"))
        until = time.monotonic() + 60
        try:
            while (big := self.big_file(fleet["probe"])) is None:  # it starts, then reads its library
                if self.process.poll() is not None or time.monotonic() > until:
                    raise RuntimeError((work / "bridge.log").read_text(encoding="utf-8")[-2000:])
                time.sleep(0.1)
        except BaseException:
            self.close()
            raise
        fleet["file"], fleet["size"] = big["file"], big["size"]  # the address is a new one at each start
        (work / "fleet.json").write_text(json.dumps(fleet), encoding="utf-8")

    def big_file(self, token: str) -> dict[str, Any] | None:
        """The file every console downloads, once the bridge offers it."""
        address = f"{self.base}/api/lantern/v1/apps?q=Big+Game"
        try:
            with urllib.request.urlopen(
                urllib.request.Request(address, headers={"Authorization": "Bearer " + token}), timeout=10
            ) as answer:
                found: list[dict[str, Any]] = json.load(answer)["items"]
                return found[0] if found else None
        except OSError:
            return None

    def ask(self) -> float:
        """How long a console waits for the discovery document, in milliseconds."""
        began = time.perf_counter()
        with urllib.request.urlopen(self.base + "/.well-known/lantern", timeout=60) as answer:
            answer.read()
        return (time.perf_counter() - began) * 1000

    def seconds(self) -> float:
        """The processor time used so far (Linux)."""
        fields = Path(f"/proc/{self.process.pid}/stat").read_text(encoding="ascii").rpartition(")")[2].split()
        return (int(fields[11]) + int(fields[12])) / 100

    def memory(self) -> int:
        """MiB in use now (Linux)."""
        for line in Path(f"/proc/{self.process.pid}/status").read_text(encoding="ascii").splitlines():
            if line.startswith("VmRSS"):
                return int(line.split()[1]) // 1024
        return 0

    def close(self) -> None:
        self.process.kill()
        self.process.wait()
        self.log.close()


@contextmanager
def bridge(
    consoles: int,
    *,
    telemetry: bool = False,
    shop: str | None = None,
    disk: float = 0,
    limit: int = 0,
    kept: bool = True,
    turns: int = 0,
) -> Iterator[tuple[Bridge, Path]]:
    work = Path(tempfile.mkdtemp(prefix="lantern-fleet-"))
    try:
        prepare(work, consoles, telemetry=telemetry, shop=shop, limit=limit, kept=kept, turns=turns)
        running = Bridge(work, disk)
        try:
            yield running, work
        finally:
            running.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def build_client(folder: Path) -> Path:
    out = folder / "fleet_client"
    subprocess.run(["go", "build", "-o", str(out), str(HERE / "fleet_client.go")], check=True)
    return out


@dataclass(frozen=True, slots=True)
class Load:
    """What the consoles and the lines are like, for every tier of a run."""

    seconds: int
    piece: int  # MiB
    speed: float  # MB/s of a console, 0 for no limit
    line: float  # MB/s of the server, likewise
    cold: bool
    shop_line: float
    disk: float  # MB/s of all the reads of the folders together, likewise
    kept: bool = True  # the bridge keeps the games of the shop
    connections: str = "4"  # of a console, or of each in turn
    limit: int = 0  # Mb/s, of the settings
    waiting: int = 0  # consoles behind those that download


def sent_by(shop: str) -> int:
    with urllib.request.urlopen(shop + "/sent", timeout=10) as answer:
        return int(answer.read())


@contextmanager
def tier_bridge(client: Path, consoles: int, downloads: int, load: Load) -> Iterator[tuple[Bridge, Path, str | None]]:
    """The bridge of a tier and, for a cold game, the remote shop it is in: its process outlives the bridge's."""
    turns = downloads if load.waiting else 0
    if not load.cold:
        with bridge(consoles, disk=load.disk, limit=load.limit, turns=turns) as (running, work):
            yield running, work, None
        return
    with tempfile.TemporaryDirectory(prefix="lantern-fleet-shop-") as folder:
        address = f"127.0.0.1:{free_port()}"
        make_big(Path(folder) / BIG_NAME)
        shop = subprocess.Popen(
            [str(client), f"-shop={address}", f"-shop-file={Path(folder) / BIG_NAME}", f"-speed={load.shop_line}"]
        )
        try:
            with bridge(consoles, shop=f"http://{address}", limit=load.limit, kept=load.kept, turns=turns) as (
                running,
                work,
            ):
                yield running, work, f"http://{address}"
        finally:
            shop.kill()
            shop.wait()


def measure(client: Path, tier: str, load: Load) -> dict[str, Any]:
    size, _, cold = tier.partition(" ")
    consoles, downloads = (int(part) for part in size.split("/"))
    load = replace(load, cold=load.cold or cold == "cold")
    with tier_bridge(client, consoles + load.waiting, downloads, load) as (running, work, shop):
        # Long enough for every connection to end several pieces, or the figure is that of a moment
        warm, seconds = (4, load.seconds) if downloads < 40 else (10, load.seconds * 4)
        warm += load.waiting // 50  # the time for them to come
        before, began = running.seconds(), time.perf_counter()
        given = sent_by(shop) if shop else 0  # it was read once already, to be hashed
        done = subprocess.run(
            [
                str(client),
                f"-fleet={work / 'fleet.json'}",
                f"-base={running.base}",
                f"-downloads={downloads}",
                f"-waiting={load.waiting}",
                f"-piece={load.piece << 20}",
                f"-speed={load.speed}",
                f"-line={load.line}",
                f"-connections={load.connections}",
                f"-warm={warm}s",
                f"-measure={seconds}s",
            ],
            check=True,
            stdout=subprocess.PIPE,
            text=True,
        )
        used, took = running.seconds() - before, time.perf_counter() - began
        figures: dict[str, Any] = json.loads(done.stdout)
        figures |= {"cpu_pct": 100 * used / took, "memory_mib": running.memory()}
        if shop:
            figures["fetched_times"] = (sent_by(shop) - given) / 1e6 / max(figures["different_mb"], 0.001)
        running.close()
        figures |= own_words(work, load.line)
        return figures


def own_words(work: Path, line: float) -> dict[str, Any]:
    """What the bridge that just stopped had written of its downloads: the part of each stage, and its verdict."""
    network = Network(work)
    try:
        whole = Span()
        for span in network.past(MINUTE, 0).values():
            whole.add(span)
        consoles: dict[str, Span] = {}
        for (_, key), span in network.past(MINUTE, 0, "console").items():
            consoles.setdefault(key, Span()).add(span)
    finally:
        network.close()
    return {
        "stages": {stage: whole.share(stage) for stage in STAGES},
        "read_part": whole.read / max(whole.sent, 1),
        "says": judge(whole, consoles, {}, int(line * 1e6)),
    }


def measure_pages(consoles: int) -> dict[str, dict[str, float]]:
    """Milliseconds to make each page (the best of three), and the longest a console waited while it was made."""
    figures: dict[str, dict[str, float]] = {}
    with bridge(consoles, telemetry=True) as (running, work):
        console = json.loads((work / "fleet.json").read_text(encoding="utf-8"))["console"]
        pages = [(site, site + path.format(console=console), path or "/") for site, path in EVERY_PAGE]
        browsers = {}
        for site, name in (("/admin", OPERATOR), ("", "probe")):
            browsers[site] = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            form = urllib.parse.urlencode({"name": name, "password": PASSWORD}).encode()
            with browsers[site].open(f"{running.base}{site or '/account'}/login", form) as answer:
                answer.read()
        waits: list[float] = []
        over = threading.Event()

        def probe() -> None:
            while not over.wait(0.03):
                waits.append(running.ask())

        asking = threading.Thread(target=probe)
        asking.start()
        try:
            for site, address, path in pages:
                times = []
                waits.clear()
                for _ in range(3):
                    began = time.perf_counter()
                    with browsers[site].open(running.base + address, timeout=300) as answer:
                        answer.read()
                        if "login" in answer.url:
                            raise RuntimeError(f"{path} asks to sign in")
                    times.append((time.perf_counter() - began) * 1000)
                time.sleep(0.1)  # the probe that waited for the last one
                figures[path] = {"ms": min(times), "console_waits_ms": max(waits, default=0.0)}
                print(f"{path:44} {min(times):7.0f} ms, a console waits {max(waits, default=0.0):7.0f} ms")
        finally:
            over.set()
            asking.join()
    return figures


def outside(
    tiers: dict[str, dict[str, Any]], budget: dict[str, Any], pages: dict[str, dict[str, float]] | None = None
) -> list[str]:
    """What is out of the budget, in words; empty when all is well. `at_least` and `at_most` hold limits by tier;
    `keeps` is the part of one tier's speed that another must still have, whatever the machine; `pages`, the limits of
    each administration page."""
    found = []
    for tier, limits in budget["at_least"].items():
        found += [
            f"{tier} {name}: {tiers[tier][name]:.4g} < {limit}"
            for name, limit in limits.items()
            if tiers[tier][name] < limit
        ]
    for tier, limits in budget["at_most"].items():
        found += [
            f"{tier} {name}: {tiers[tier][name]:.4g} > {limit}"
            for name, limit in limits.items()
            if tiers[tier][name] > limit
        ]
    for one in budget["keeps"]:
        part = tiers[one["tier"]]["mb_s"] / max(tiers[one["of"]]["mb_s"], 0.001)
        if part < one["part"]:
            found.append(f"{one['tier']} sends {part:.0%} of what {one['of']} does, less than {one['part']:.0%}")
    for path, figures in (pages or {}).items():
        found += [
            f"page {path} {name}: {figures[name]:.0f} > {limit}"
            for name, limit in budget["pages"]["at_most"].items()
            if figures[name] > limit
        ]
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tiers", nargs="*", default=TIERS, metavar="CONSOLES/DOWNLOADS[ cold]")
    parser.add_argument(
        "--seconds", type=int, default=7, help="how long a tier is measured; four times that from 40 downloads on"
    )
    parser.add_argument("--piece", type=int, default=2, help="MiB a console asks for at a time")
    parser.add_argument("--console", default="switch2-wired", help=f"{', '.join(CONSOLES)}, or MB/s")
    parser.add_argument("--line", type=float, default=0, metavar="GBITS", help="the server's line, in Gb/s")
    parser.add_argument("--cold", action="store_true", help="the game comes from a remote shop")
    parser.add_argument("--unkept", action="store_true", help="the bridge does not keep the games of that shop")
    parser.add_argument("--shop-line", type=float, default=0, metavar="GBITS", help="that shop's line, in Gb/s")
    parser.add_argument("--disk", type=float, default=0, metavar="MB/S", help="slow the disk of the folders down")
    parser.add_argument("--connections", default="4", help="of a console; 8,1: of every other one")
    parser.add_argument("--limit", type=int, default=0, metavar="MBITS", help="the limit of the settings, in Mb/s")
    parser.add_argument("--waiting", type=int, default=0, metavar="CONSOLES", help="more of them that wait their turn")
    parser.add_argument("--pages", type=int, metavar="CONSOLES", help="time the administration pages too")
    parser.add_argument("--json", type=Path, help="write the figures to this file")
    parser.add_argument(
        "--budget", type=Path, help="run the tiers and the pages of this file and fail when one is out of its limits"
    )
    args = parser.parse_args()
    budget = json.loads(args.budget.read_text(encoding="utf-8")) if args.budget else None
    speed = CONSOLES[args.console] if args.console in CONSOLES else float(args.console)
    shop_line = args.shop_line * 125
    load = Load(args.seconds, args.piece, speed, args.line * 125, args.cold, shop_line, args.disk, not args.unkept)
    load = replace(load, connections=args.connections, limit=args.limit, waiting=args.waiting)
    tiers: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="lantern-fleet-client-") as folder:
        client = build_client(Path(folder))
        for tier in budget["tiers"] if budget else args.tiers:
            one = tiers[tier] = measure(client, tier, load)
            print(
                f"{tier:12} {one['mb_s']:6.0f} MB/s, {one['pieces_s']:4.0f} pieces/s, another request waits "
                f"{one['wait_ms']:5.0f} ms (95 %: {one['wait_p95_ms']:5.0f}), processor {one['cpu_pct']:3.0f} %, "
                f"{one['memory_mib']} MiB, {one['errors']} errors {one['what'] or ''}"
                + (f", each byte fetched {one['fetched_times']:.1f} times" if "fetched_times" in one else "")
                + (
                    f"\n{'':12} {load.waiting} more wait: told their place in {one['told_ms']:.1f} ms "
                    f"(95 %: {one['told_p95_ms']:.1f}; {one['arrived_p95_ms']:.0f} while they all came), {one['asks_s']:.1f} ask a second"
                    if load.waiting
                    else ""
                ),
                f"\n{'':12} a console gets {one['middle_mb_s']:.3g} MB/s, from {one['slowest_mb_s']:.3g} to {one['fastest_mb_s']:.3g}"
                f"\n{'':12} it says {one['says']}: "
                + ", ".join(f"{stage} {part:.0%}" for stage, part in one["stages"].items()),
                flush=True,
            )
    figures: dict[str, Any] = {"tiers": tiers}
    pages = None
    if consoles := args.pages or (budget["pages"]["consoles"] if budget else 0):
        pages = measure_pages(consoles)
        figures["pages"] = {"consoles": consoles, "of": pages}
    if args.json:
        args.json.write_text(json.dumps(figures, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    wrong = outside(tiers, budget, pages) if budget else []
    for line in wrong:
        print(f"OUT OF BUDGET {line}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
