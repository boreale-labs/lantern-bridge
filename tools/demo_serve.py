# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A bridge over a made-up library, for the screenshots of the website (tools/site_shots.mjs).

python tools/demo_serve.py PORT   (prints "ready" once the library is hashed)

The games are made up (names and ids), the files are sparse and empty; nothing here is a real library. With
DEMO_LANGUAGE=fr, what a person would have typed (the bridge's name, a console's, the message sent) is in that
language (tools/demo_texts.json); with DEMO_PICTURES=<folder>, the games have their covers (<name>.png, the
drawings of site/assets/covers/) and the message its picture (race-night.png). With DEMO_NETWORK=line (or shop, bridge,
consoles, quiet…, as network.STATES), the page Network has a quarter of downloads, held back there now. With
DEMO_CONSOLES=<number>, noah has that many consoles more to send games to.
DEMO_QUEUE=<number>, that many consoles wait their turn while three of them download.
DEMO_MIRRORS=1, three machines are mirrors, one of which stopped, and a fourth asks to be one. With
DEMO_STANDBY=copies, runs, closed or back, the page of the standby shows that moment. DEMO_BRIDGES=1, two more made-up
bridges run beside this one, linked with it: one of its own that gives and is given, and one of somebody else; with DEMO_BRIDGES=spent, the first
had all it may take this month. DEMO_ASKS=1, the server requires and proposes choices of telemetry, and a console
that agreed to them waits to be paired (its code is 7KQ2-M9XD).
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import struct
import sys
import tempfile
import threading
import time
import zlib
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import demo_homebrew
import httpx
import uvicorn
from lantern import e2e
from lantern import signatures as sig
from lantern.digest import format_digest, sha256_hex
from lantern.messages import plain_rich
from lantern.models import AppBackup, AppEncryption, Homebrew, Image
from lantern.server import app_messages
from lantern.server.accounts import utc
from lantern.server.activity import StoredActivity, new_activity_id
from lantern.server.app_backups import new_backup_id
from lantern.server.library import Account, make_package
from lantern.server.pickups import StoredConsole, StoredPickup, new_pickup_id
from lantern.server.title_requests import StoredRequest
from lantern.telemetry import week_of
from lantern.uid import new_uid

from lantern_bridge import composer, targeting
from lantern_bridge import speeds as speeds_page
from lantern_bridge.account.diary import Content
from lantern_bridge.admin import network_page, presets
from lantern_bridge.app import make_app
from lantern_bridge.atlas import Atlas
from lantern_bridge.atlas_images import AtlasImages
from lantern_bridge.config import MBPS, Config, FolderSource, LanternSource, LimitsPlan, QueuePlan, TelemetryPlan
from lantern_bridge.follows import Follow
from lantern_bridge.history import Delta
from lantern_bridge.line import Seat, _Part
from lantern_bridge.messages import Desk
from lantern_bridge.network import _PUT, ALL, Minute, Span, Times, Took, Usual
from lantern_bridge.notice_events import reader_of
from lantern_bridge.sendings import Sending, mark_of
from lantern_bridge.shares import Readers, Share, month_of
from lantern_bridge.sources.sheets import Picture, Sheet
from lantern_bridge.standby import Place, Return
from lantern_bridge.standin import StandIn
from lantern_bridge.traffic import Client

TEXTS = json.loads((Path(__file__).parent / "demo_texts.json").read_text(encoding="utf-8"))[
    os.environ.get("DEMO_LANGUAGE", "en-US")
]
PICTURES = Path(os.environ["DEMO_PICTURES"]) if "DEMO_PICTURES" in os.environ else None
PASSWORD = "correct horse battery staple"
MB = 1024 * 1024
# name, title number, size in MB, version code of the update (0: none), size of the update in MB
GAMES = [
    ("Frostline Tales", 1, 560, 196608, 90),
    ("Moss & Ember", 2, 300, 65536, 40),
    ("Cinder Harbor", 3, 420, 0, 0),
    ("Paper Comet", 4, 180, 65536, 25),
    ("Tidepool Racers", 5, 640, 131072, 60),
    ("Lumen Drift", 6, 240, 0, 0),
    ("Orchard Knights", 7, 520, 65536, 70),
    ("Saltmarsh Detective", 8, 150, 0, 0),
    ("Kite Valley", 9, 380, 131072, 35),
    ("Ember Quarry", 10, 270, 0, 0),
]


def build(root: Path):  # type: ignore[no-untyped-def]
    games = root / "games"
    games.mkdir(parents=True)
    for name, number, size, update, update_size in GAMES:
        title = f"0100ABCD{number:04X}0000"
        with (games / f"{name} [{title}][v0].nsp").open("wb") as file:
            file.truncate(size * MB)
        if update:
            with (games / f"{name} [{title[:13]}800][v{update}].nsp").open("wb") as file:
                file.truncate(update_size * MB)
    linked = neighbours(root) if "DEMO_BRIDGES" in os.environ else {}
    config = Config(
        uid=new_uid(),
        name=TEXTS["bridge"],
        atlas=False,
        # tools/site_shots.mjs is the proxy of one page, whose address is in the picture
        trusted_proxies=["127.0.0.0/8"],
        admin_hosts=["127.0.0.1", "games.example.org"],
        tls_spki="3f9a1c07b2e455d0" + "ab" * 24,
        sources=[FolderSource("games", games), *linked],
        telemetry=TelemetryPlan(
            rankings_accounts=3,
            required=("system", "play", "view", "statistics") if "DEMO_ASKS" in os.environ else (),
            proposed=("apps", "history") if "DEMO_ASKS" in os.environ else (),
        ),
        networks={"192.168.20.0/24": "Club"} if "DEMO_NETWORK" in os.environ else {},
        limits=LimitsPlan(total_mbps=400, hours=[{"start": "18:00", "end": "23:00", "mbps": 160}], places={"Club": 200})
        if "DEMO_NETWORK" in os.environ
        else LimitsPlan(),
    )
    app = make_app(config, root / "state", run=False)
    store = app.state.admin
    assert store.create(store.setup_code() or "", "maya", PASSWORD, app.state.accounts) is None
    while app.state.runtime.cycle(batch=50):
        pass
    covers(app)
    series(app, root / "state")
    people(app)
    activity(app)
    if "DEMO_NETWORK" in os.environ:
        network(app, os.environ["DEMO_NETWORK"])
    if "DEMO_QUEUE" in os.environ:
        waiting(app, int(os.environ["DEMO_QUEUE"]))
    if "DEMO_MIRRORS" in os.environ:
        mirrors(app)
    if "DEMO_STANDBY" in os.environ:
        spare(app, os.environ["DEMO_STANDBY"])
    if linked:
        link(app, linked)
    if "DEMO_ASKS" in os.environ:
        asking(app)
    return app


def asking(app) -> None:  # type: ignore[no-untyped-def]
    """A console that agreed to what the server requires waits for its user, under a code the pictures can type."""
    desk = app.state.admin_pages.lantern.desk
    entry = desk.start(
        TEXTS.get("pairing", "Living room Switch"),
        ("library", "account"),
        None,
        agreed=("system", "play", "view", "statistics"),
    )
    entry.code = "7KQ2-M9XD"


def waiting(app, count: int) -> None:  # type: ignore[no-untyped-def]
    """A waiting line that does not move: three consoles have their turn, `count` wait, noah's Switch among them."""
    runtime, accounts = app.state.runtime, app.state.accounts
    line, network = runtime.line, runtime.network
    network.line = 100 * 125_000
    line.configure(QueuePlan(passes_a_week=2))
    files = sorted(runtime.browser.catalog().titles.values(), key=lambda title: -sum(f.size for f in title.files))[:6]
    names = ("Kitchen", "Attic", "Red Switch", "Living room", "Camper van", "Club 1", "Club 2", "Bedroom", "Garage")
    people_here = [user.name for user in accounts.users() if user.state == "active"]
    mine = next(device for device in accounts.devices("noah") if not device.suspended)
    seats = []
    for n in range(count + 3):
        if n == 5:
            device = mine
        else:
            who = people_here[n % len(people_here)]
            name = names[n % len(names)] + (f" {n // len(names) + 1}" if n >= len(names) else "")
            _, device = accounts.issue(who, name, accounts.user(who).scopes)
        seats.append(device)
    now, speeds = line._now(), {}
    for n, device in enumerate(seats):
        title = files[n % len(files)]
        file, size = max(title.files, key=lambda f: f.size), (3 + n * 7 % 11) << 30
        turn = n < 3
        seat = Seat(f"d:{device.id}", f"device:{device.id}", device.user, now - 60 * (30 - n % 28), now - 20)
        seat.parts[file.sha256] = _Part(size, int(size * (0.72, 0.41, 0.12)[n]) if turn else 0, now + 3600)
        seat.cost, seat.turn, seat.begun, seat.came = 4 * MB, turn, turn, now - 300
        if n == 3:
            seat.passed = "given"
        elif n == 6:
            seat.heard = now - 11 * 60
        elif n == 7:
            seat.can_wait = False
        speeds[seat.machine] = (4.4 - n * 0.3) * MB
        line._seats[seat.key] = seat
    runtime.pacer.rate_of = lambda key: speeds.get(key) if any(k == key for k in list(speeds)[:3]) else None
    line.usual = lambda key: 12 * MB
    line._opened, line.rate, line.turns_given = now - 1260, 11.0 * MB, 9
    line.set_rank("console", seats[4].id, "last")


def neighbours(root: Path):  # type: ignore[no-untyped-def]
    """Two made-up bridges that run on this machine too, as the sources they are here, each with its invitation."""
    found = {}
    for name, sid, friend, numbers in (("Holiday home", "holiday", False, (1, 2, 4)), ("Lou", "lou", True, (3, 5))):
        games = root / sid / "games"
        games.mkdir(parents=True)
        for number, game in enumerate(("Lantern Lake", "Copper Fjord", "Night Ferry", "Snowbound", "Little Atlas"), 1):
            if number in numbers:
                with (games / f"{game} [0100ABCE{number:04X}0000][v0].nsp").open("wb") as file:
                    file.truncate((60 + 20 * number) * MB)
        config = Config(uid=new_uid(), name=name, atlas=False, sources=[FolderSource("games", games)])
        app = make_app(config, root / sid / "state", run=False)
        while app.state.runtime.cycle(batch=50):
            pass
        app.state.accounts.create_user("ludo", ["library"])
        app.state.runtime.shares.keep(Share("ludo", "Ludo", "everything"))
        until = utc(datetime.now(UTC) + timedelta(days=1))
        code = app.state.accounts.create_invitation("ludo", ["library"], until, 1).code
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
        threading.Thread(target=server.run, daemon=True).start()
        while not server.started:
            time.sleep(0.05)
        port = server.servers[0].sockets[0].getsockname()[1]
        found[LanternSource(sid, f"http://127.0.0.1:{port}/", friend=friend)] = code
    return found


def link(app, linked) -> None:  # type: ignore[no-untyped-def]
    """Lets this bridge in at the two, and gives the first some games back."""
    runtime, accounts = app.state.runtime, app.state.accounts
    for source, code in linked.items():
        attempt = runtime.links.begin(source.id, runtime.open_shop(source), runtime.config.name, code)
        while attempt.going:
            time.sleep(0.05)
        runtime.read_now(source.id)
    while runtime.cycle(batch=50):
        pass
    chosen = frozenset(f"0100ABCD{number:04X}0000" for number in (1, 4, 5, 9))
    for name, account, source, friend in (
        ("Holiday home", "holiday-home", "holiday", False),
        ("Noor", "noor", "", True),
    ):
        share = Share(
            account,
            name,
            "everything" if source else "games",
            titles=chosen,
            source=source,
            friend=friend,
            monthly_gib=200 if source else 0,
        )
        runtime.shares.keep(share)
        accounts.create_user(account, ["library"])
        if source:
            accounts.issue(account, name, ["library"])
        else:
            accounts.create_invitation(account, ["library"], utc(datetime.now(UTC) + timedelta(days=7)), 1)
    runtime.shares.show("lou", Readers(accounts=frozenset({"noah"})))
    # What people here would like is asked of Lou, and Noor would like two games: one is here and not shared
    asks = [r for r in runtime.asks.requests() if r.status == "open"]
    for request in asks[:1]:
        runtime.shares.ask("lou", request.title_id, request.name or "")
        runtime.shares.answered("lou", [request.title_id], {request.title_id: ("open", "")})
    for number, title_id in enumerate(("0100ABCD00020000", "0100ABCF00770000")):
        name = None if number == 0 else "Paper Harbor"
        runtime.asks.add(StoredRequest(f"r_noor{number}", "noor", "switch", title_id, "open", utc(), name=name))
    past = {month_of(time.time(), 1): 143 << 30}
    runtime.shares._given["holiday-home"]["took"] = past  # what no made-up bridge took
    runtime.shares.took("holiday-home", (200 if os.environ["DEMO_BRIDGES"] == "spent" else 86) << 30)


def mirrors(app) -> None:  # type: ignore[no-untyped-def]
    """Made-up mirrors: one that a network has for itself, one that is busy, one that stopped, and one that waits to be
    accepted."""
    found, accounts, now = app.state.mirrors, app.state.accounts, time.monotonic()
    accounts.create_user("mirrors", ["library"])
    files = [a.sha256 for a in app.state.runtime.projection.library.apps()]
    for name, host, held, size, sending, line, part, consoles in (
        ("Club", "club.example.org", files[:12], 214, 21, 300, 0.41, 24),
        ("Harbor", "harbor.example.org", files[:9], 148, 38, 125, 0.91, 41),
        ("Old mill", "mill.example.org", files[:7], 96, 0, 60, 0.0, 0),
        ("Lighthouse", "lighthouse.example.org", [], 0, 0, 0, 0.0, 0),
    ):
        accounts.issue("mirrors", name, ["library"])
        device = next(d for d in accounts.devices("mirrors") if d.device == name)
        said = {"schema": 1, "url": f"https://{host}/api/mirror", "version": "0.1.0", "room": 900 << 30, "held": held}
        said |= {"size": size << 30, "sending": sending, "load": "medium" if part > 0.5 else "low"}
        said |= {"capacity": line * 1_000_000, "rate": int(line * part * 1_000_000)}
        for state in ("on", None):
            found.note(device, "192.0.2.9", said, uid="0" * 32, key="", hidden=lambda _platform, _title: False)
            if state and held:
                found.set(device.id, state)
        one = next(m for m in found.all() if m.device == device.id)
        one.reached = one.proved = (name != "Old mill") if held else None
        one.checked, one.took, one.looked = time.time() - 95, 0.031, now
        one.listens, one.asked, one.asked_at = name == "Club", now, time.time() - 25
        one.named = {f"{n}": (now, 6e6) for n in range(consoles)}
        if name == "Club" and app.state.runtime.config.networks:
            found.plan(device.id, ["Club"], 0)


def spare(app, moment: str) -> None:  # type: ignore[no-untyped-def]
    """Two made-up bridges that stand in for each other, at one moment of their story."""
    runtime, accounts, now = app.state.runtime, app.state.accounts, time.time()
    config, mine, left, runs = runtime.config, app.state.standby, app.state.deposits, app.state.standins
    runs.look = lambda: None  # nothing starts here
    config.backup.key = "age1" + "q" * 58
    config.sources.append(LanternSource("harbor", "https://harbor.example.org", copies="light"))
    copy = {"kind": "copy", "sha256": "a" * 64, "size": 3_400_000, "at": now - 540}
    mine.places["harbor"] = Place("harbor", None, name="Harbor", state="on", heard=now, copies=[copy])  # type: ignore[arg-type]
    accounts.create_user("bridges", ["library"])
    for name, state, ago in (("Harbor", "on", 540), ("Lighthouse", "waiting", 0)):
        accounts.issue("bridges", name, ["library"])
        device = next(d for d in accounts.devices("bridges") if d.device == name)
        said = {"schema": 1, "uid": name.lower().ljust(32, "0"), "machine": name.lower().ljust(16, "0"), "number": 0}
        said |= {"name": name, "key": "", "version": "0.1.0", "address": f"https://{name.lower()}.example.org"}
        left.note(device, said, uid=config.uid, name=config.name)
        if state == "on":
            one = left.set(device.id, state)
            folder = left.folder / device.id
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / f"copy-{int(now) - ago}-{'b' * 64}.age").open("wb") as file:
                file.truncate(5 * MB)
            if moment == "runs":
                one.heard, one.at = float("-inf"), now - 7200
                run = StandIn(device.id, name, one.uid, 8090, 1, "on", now - 5400, now - 7900, ["ROMM_TOKEN"])
                run.ready = True
                runs._found[device.id] = run
    if moment in ("closed", "back"):
        known = {"number": 1, "source": "harbor", "name": "Harbor", "address": "https://games.example.org"}
        mine._keep(closed={"why": "superseded", "at": now - 300, "heard": now - 20, **known})
    if moment == "back":
        mine.coming = Return("harbor", "")
        mine.coming.step, mine.coming.share = "taking", 0.62
    if moment == "copies":
        day = "2026-12-20T18:20:00Z"
        kept = [{"kind": "account", "id": "account:noor", "name": "noor", "created": day, "backups": 2}]
        kept.append({"kind": "console", "id": "console:1", "user": "maya", "name": "Kitchen", "created": day})
        mine._keep(strays=kept)


def covers(app) -> None:  # type: ignore[no-untyped-def]
    """The games' covers, as a source that has sheets would give them."""
    if PICTURES is None:
        return
    projection = app.state.runtime.projection
    sheets = projection.sheets["games"] = {}
    for name, number, *_ in GAMES:
        title = f"0100ABCD{number:04X}0000"
        file = PICTURES / f"{name.replace(' & ', ' ').replace(' ', '-').lower()}.png"
        ref = projection.shop_images.keep(file.read_bytes(), "png")
        url = f"{projection.library.base}/v1/media/{projection.library.add_media(ref, 'png')}"
        projection._pictures["games", file.name] = Image(url=url, width=480, height=640, sha256=ref.sha256)
        sheets[title] = Sheet(title, icon=Picture(file.name, 480, 640))
    projection.refresh()


#: Games to come, made up: the name, the days from today (or the start of a vague period), its precision, the drawing.
UPCOMING = (
    ("Glasswater Run", 2, "day", "tidepool-racers", "01"),
    ("Pinewater Post", 4, "day", "lumen-drift", "01"),
    ("Clockwork Meadow", 6, "day", "paper-comet", "04"),
    ("Driftwood Parade", 13, "day", "kite-valley", "01"),
    ("Hollow Bell", 16, "day", "saltmarsh-detective", "01"),
    ("The Cartographer's Owl", 9, "day", "moss-ember", "01"),
    ("Sky Allotment", 23, "day", "orchard-knights", "04"),
    ("Midnight Ferry Club", 31, "day", "cinder-harbor", "01"),
    ("Quarry Lights", 44, "day", "ember-quarry", "04"),
    ("Snowline Post", 58, "day", "frostline-tales", "01"),
    ("Comet Kitchen", 66, "month", "paper-comet", "01"),
    ("Deep Valley Radio", 150, "quarter", "kite-valley", "04"),
    ("Saltwind", 400, "year", "saltmarsh-detective", "01"),
)


def upcoming_games(app, state: Path, games: dict) -> dict:  # type: ignore[no-untyped-def, type-arg]
    """What ``dates.json`` would announce, with the covers Atlas would name, drawn ones standing for IGDB's."""
    listed, drawn, today = {}, {}, datetime.now(UTC).date()
    for n, (name, days, precision, cover, prefix) in enumerate(UPCOMING, 1):
        title, when = f"{prefix}00ABCE{n:04X}0000", today + timedelta(days=days)
        start = when if precision == "day" else when.replace(day=1)
        if precision == "quarter":
            start = start.replace(month=(start.month - 1) // 3 * 3 + 1)
        elif precision == "year":
            start = start.replace(month=1)
        day = int(f"{start:%Y%m%d}")
        listed[title] = {"name": name, "expected": [day, precision]}
        if precision == "day":
            listed[title] = {"name": name, "eshop": {"US": [day, f"7001000000{n:04d}"]}}
        games[title] = {"name": name, "igdb_cover": f"demo{n:03d}"}
        drawn[f"demo{n:03d}"] = cover
    if PICTURES is not None:

        def give(request: httpx.Request) -> httpx.Response:
            ident = request.url.path.rsplit("/", 1)[-1].removesuffix(".jpg")
            return httpx.Response(200, content=(PICTURES / f"{drawn[ident]}.png").read_bytes())

        client = httpx.Client(transport=httpx.MockTransport(give))
        app.state.runtime.atlas_images = AtlasImages(state / "atlas-images", client=client, pause=0)
    return listed


def series(app, state: Path) -> None:  # type: ignore[no-untyped-def]
    """What Atlas would say of the games, as its copies would give it: the series of some, what the press and the
    players thought, the games most like each, how well known it is and where else it is sold; made up too."""
    ids = [f"0100ABCD{number:04X}0000" for _, number, *_ in GAMES]
    games = {title: {"name": name} for title, (name, *_) in zip(ids, GAMES, strict=True)}
    for title in ids[:3]:
        games[title]["series"] = [["Q900000001", "Tidelands"]]
    games[ids[0]] |= {
        "modes": [["Q1", "single-player"], ["Q2", "co-op"]],
        "themes": [["1", "Fantasy"], ["2", "Survival"]],
        "critics": [84, 27, "OpenCritic"],
        "igdb_rating": [81, 412],
        "steam": {"positive": 932, "negative": 68},
    }
    # the others have some of the figures the library is sorted and narrowed by, and two have none
    themes = ["Fantasy", "Mystery", "Open world", "Comedy", "Survival", "Science fiction"]
    for at, score in ((1, 91), (2, 77), (4, 68), (6, 88), (7, 73), (8, 82)):
        games[ids[at]] |= {"themes": [["1", themes[at % len(themes)]]], "critics": [score, 12, "OpenCritic"]}
    popular = {ids[0]: [72, 45, 84]} | {
        ids[at]: [renown, trend] for at, renown, trend in ((1, 88, 6), (3, 54, 120), (5, 31, -12), (6, 63, 30))
    }
    sides = {
        "games": games,
        "versions": {ids[0]: {"langs": ["en", "fr", "de", "es", "ja", "zh-Hans"], "players": 4}},
        "similar": {ids[0]: [[ids[n], 90 - n] for n in (1, 5, 3, 8, 6)]},
        "popular": popular,
        "also": {ids[0]: {"steam": ["1"], "gog": ["frostline-tales"]}},
    }
    sides["dates"] = upcoming_games(app, state, games)
    for kind, listed in sides.items():
        copy = state / ("atlas.json" if kind == "games" else f"atlas-{kind}.json")
        document = {"schema": 1, "games": listed}
        copy.write_text(json.dumps({"schema": 1, "fetched": time.time(), "atlas": document}), "utf-8")
    runtime = app.state.runtime
    runtime.atlas = runtime.projection.atlas = Atlas(state / "atlas.json")
    runtime.projection.refresh()


def followed(app) -> None:  # type: ignore[no-untyped-def]
    """What two people follow, and what came for it."""
    notices, now = app.state.notices, time.time()
    (first, name), (second, other) = ((f"0100ABCD{number:04X}0000", name) for name, number, *_ in GAMES[2:4])
    for person in ("noah", "mia"):
        who = reader_of(app.state.accounts.user(person))
        for what, ident, label in (
            ("game", first, name),
            ("game", second, other),
            ("series", "Q900000001", "Tidelands"),
        ):
            notices.wait_for(who, Follow(what, ident, label, now), 200)
        facts = {"games": f"{first}\n{second}", "came": f"{first} base\n{second} update"}
        notices.tell("followed", facts, to=who, key="demo", count=2)


def people(app) -> None:  # type: ignore[no-untyped-def]
    """Made-up operators, accounts and consoles, for the accounts pages (first names that belong to no one here)."""
    accounts, held = app.state.accounts, app.state.people
    for name, role in (("theo", "manager"), ("alba", "observer")):  # they run the bridge, and play on no console
        made = accounts.create_user(name, ())
        held.give(made, (role,))
        assert held.set_password(made, PASSWORD, None) is None
    if "DEMO_ROLE" in os.environ:  # one made here, for the site's picture of the roles (tools/site_shots.mjs)
        assert (
            held.roles.create(TEXTS["role"], ("library.view", "library.manage", "requests.manage", "news.publish"))
            is None
        )
        held.give(accounts.user("alba"), ("observer", TEXTS["role"]))
    accounts.create_user("noah", presets.PRESETS["full"])
    accounts.create_user("mia", presets.PRESETS["child"])
    accounts.update_user("mia", rating_cap=presets.cap_from("child", "10", False)[0])
    accounts.create_user("zoe", presets.PRESETS["guest"])
    accounts.create_user("sam", presets.PRESETS["full"], state="frozen")
    for number, (user, device) in enumerate(
        (("noah", "Living room"), ("noah", "Travel Lite"), ("mia", TEXTS["kids_room"]), ("zoe", "Guest console"))
    ):
        key = sig.DeviceKey(bytes([number + 1] * 32)).public
        _, paired = accounts.issue(user, device, accounts.user(user).scopes, key=key)
        if user == "mia":
            accounts.used(paired.id, utc(datetime.now(UTC) - timedelta(hours=4)))
    accounts.create_user("juno", presets.PRESETS["full"])
    accounts.create_invitation("juno", presets.PRESETS["full"], utc(datetime.now(UTC) + timedelta(days=7)), 1)
    # noah and mia sign in to their own pages (over http, on this very machine only)
    for name in ("noah", "mia"):
        app.state.people.use_link(app.state.people.make_link(accounts.user(name)), password=PASSWORD)
    diary, now = app.state.runtime.diary, time.time()
    diary.forget("noah")
    for ago, kind, device, number, part, size in (
        (25 * 86400, "signed_in", "Living room", 0, "", 0),
        (24 * 86400, "download", "Living room", 1, "base", 560),
        (24 * 86400 - 900, "download", "Living room", 1, "update", 90),
        (12 * 86400, "signed_in", "Travel Lite", 0, "", 0),
        (12 * 86400 - 600, "download", "Travel Lite", 9, "base", 380),
        (6 * 86400, "request", "Living room", 0, "", 0),
        (2 * 86400, "save", "Travel Lite", 1, "", 0),
        (5400, "download", "Travel Lite", 4, "base", 180),
    ):
        name = GAMES[number - 1][0] if number else "Lighthouse Letters" if kind == "request" else ""
        what = f"0100ABCD{number:04X}0000" if number else "0100ABCD00F00000" if kind == "request" else None
        at = utc(datetime.fromtimestamp(now - ago, UTC))
        item = StoredActivity(new_activity_id(), "noah", kind, at, device, device, "switch" if what else None, what)
        diary.add(dataclasses.replace(item, name=name or None), utc(datetime.fromtimestamp(now - ago - 86400, UTC)))
        if size and what:
            diary.sent("noah", device, what, part, size * MB, began=time.monotonic() - size / (4 + number % 5))
            diary.flush()
    own_network(app, "noah")
    app.state.runtime.family.give(accounts.user("mia"), accounts.user("noah"))
    for ago, number, size in ((3 * 86400, 2, 310), (86400 + 3600, 7, 95), (4 * 3600, 5, 240)):
        what, room = f"0100ABCD{number:04X}0000", TEXTS["kids_room"]
        at = utc(datetime.fromtimestamp(now - ago, UTC))
        item = StoredActivity(new_activity_id(), "mia", "download", at, room, room, "switch", what)
        diary.add(dataclasses.replace(item, name=GAMES[number - 1][0]), utc(datetime.fromtimestamp(now - 8e6, UTC)))
        diary.sent("mia", room, what, "base", size * MB, began=time.monotonic() - size / 5)
        diary.flush()
    app_backups(app)
    lantern = app.state.admin_pages.lantern
    telemetry(app)
    brews(app)
    demo_homebrew.fill(app, "save-lagoon", "pocket-shelf", "fern-files", "root-kit-bag")
    fleet(app)
    downloads(app)
    lantern.telemetry.store.keep_rankings(None)  # those of the first look at the library, before anybody agreed
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    now, lantern.telemetry.now = lantern.telemetry.now, lambda: today - timedelta(days=today.weekday())
    lantern.rankings()  # as on Monday, when the activity holds the four weeks
    lantern.telemetry.now = now
    for user, device, text in (
        ("mia", TEXTS["kids_room"], "Can I have Tidepool Racers on my console too?"),
        ("noah", "Travel Lite", "Kite Valley stops at the second level since its update."),
    ):
        Desk(lantern, Account(scopes=frozenset({"messages"}), name=user, device_name=device)).write(
            text, f"demo-message-{user}"
        )
    lantern.write_message("I put the previous update back: try again tonight.", user="noah", author="Maya")
    chosen_message(app)
    message_views(app)
    rich_message(app)
    wished(app)
    followed(app)
    sent_games(app)


def wished(app) -> None:  # type: ignore[no-untyped-def]
    """The games people ask for: made up, as the library's are. Two of them were answered."""
    runtime, lantern, now = app.state.runtime, app.state.admin_pages.lantern, datetime.now(UTC)
    runtime.asks.asked = None  # the journal of the demo has its own lines
    for number, (name, days, *users) in enumerate(
        (
            ("Lighthouse Letters", 0.9, "noah", "mia"),
            ("Marble Couriers", 3, "noah"),
            ("Saltmarsh Detective 2", 5, "mia"),
            ("Gale Riders", 20, "noah"),
            ("Kite Valley", 30, "mia"),
        )
    ):
        title = f"0100ABCD{240 + number:04X}0000" if name != "Kite Valley" else "0100ABCD00090000"
        for user in users:
            at = utc(now - timedelta(days=days, minutes=7 * users.index(user)))
            runtime.requests.add(StoredRequest(f"demo{number}{user}", user, "switch", title, "open", at, name=name))
    lantern.answer_request("demo3noah", "declined", "It is not sold any more.")
    lantern.answer_request("demo4mia", "done")


def sent_games(app) -> None:  # type: ignore[no-untyped-def]
    """What noah sent to their consoles, and how far each game went."""
    accounts, now = app.state.accounts, datetime.now(UTC)
    store, scopes = accounts.pickups, accounts.user("noah").scopes
    for n in range(int(os.environ.get("DEMO_CONSOLES", "0"))):
        accounts.issue("noah", f"Club console {n + 1:04d}", scopes, key=sig.DeviceKey(n.to_bytes(32, "big")).public)
    devices = accounts.devices("noah")
    for device in devices:
        store.set_console(
            "noah", StoredConsole(device.id, "switch", "auto" if device.device == "Living room" else "ask")
        )
    ids = {d.device: d.id for d in devices}
    everywhere = [(6, name, "waiting", None, 0.4) for name in ids if name.startswith("Club")][:900]
    for number, console, state, reason, days in (
        (7, "Travel Lite", "failed", "space", 9),
        (5, "Travel Lite", "declined", None, 6),
        (8, "Living room", "installed", None, 5),
        *everywhere,
        (6, "Living room", "installed", None, 0.4),
        (6, "Travel Lite", "queued", None, 0.3),
        (9, "Travel Lite", "waiting", None, 0.01),
    ):
        name, at = next(name for name, n, *_ in GAMES if n == number), utc(now - timedelta(days=days))
        title = f"0100ABCD{number:04X}0000"
        one = StoredPickup(new_pickup_id(), "noah", "switch", title, ids[console], state, at, at, name, reason)
        store.leave([one], None)


def snow() -> bytes:
    """A made-up picture: mountains under the snow, at night."""
    width, height = 640, 360
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            peak = min(abs(x - 200) * 0.9 + 70, abs(x - 470) * 0.75 + 130)
            ground = 290 + 14 * math.sin(x / 90)
            if y > ground:
                rows += bytes((232, 242, 247))
            elif y > peak:
                rows += bytes((240, 246, 250) if y < peak + 45 and peak < 150 else (38, 70, 108))
            else:
                rows += bytes((24 + y // 6, 38 + y // 4, 78 + y // 3))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def rich_message(app) -> None:  # type: ignore[no-untyped-def]
    """An announcement with everything a message may hold, and the answers to it."""
    pages = app.state.admin_pages
    form = {
        "title": TEXTS["title"],
        "body": f"{TEXTS['when']}\n\n{TEXTS['bring']}",
        "days": "7",
        "level": "info",
        "display": "poster",
        "image": pages.lantern.keep_message_image(
            (PICTURES / "race-night.png").read_bytes() if PICTURES is not None else snow()
        ),
        "action1": "answer",
        "action1_answer1": TEXTS["yes"],
        "action1_answer2": TEXTS["maybe"],
        "action1_answer3": TEXTS["no"],
    }
    draft = composer.compose(form, pages.lantern.message_parts, pages.shelf())
    sent = pages.lantern.write_message(**draft, everyone=True)
    readers = [u.name for u in app.state.accounts.users() if "messages" in u.scopes and u.state == "active"]
    for number, user in enumerate(readers):
        desk = Desk(pages.lantern, Account(scopes=frozenset({"messages"}), name=user))
        if number % 6 != 5:
            desk.saw([sent.id])
            if number % 5 != 4:
                desk.answer(sent.id, "c3" if number % 7 == 3 else "c2" if number % 5 == 2 else "c1")


def chosen_message(app) -> None:  # type: ignore[no-untyped-def]
    """A message to the consoles whose system was old nine days ago, which goes on; some have updated since."""
    lantern, now = app.state.admin_pages.lantern, datetime.now(UTC)
    sent, body = now - timedelta(days=9), "The system 23.1.0 is out: Tidepool Racers needs it to play together."
    asked = '{"schema":1,"match":"all","conditions":[{"field":"firmware","operator":"lt","value":"23.1.0"}]}'
    fields = {"filter": asked}
    aim = targeting.read_aim(fields, now.date())
    records, everyone = lantern.telemetry.entries(), targeting.readers(app.state.accounts)
    chosen = [r for r in records if "messages" in r.uses and r.user in everyone]
    until = utc(now + timedelta(days=21))
    one = Sending("demo-chosen-0123456789", utc(sent), aim.rule, aim.age, until, None, "maya", "30", {"body": body})
    sendings = app.state.runtime.messages.sendings
    sendings.keep(one)
    app_messages.utc = lambda: utc(sent)
    lantern.write_to_consoles(body, chosen, client_id=one.id)
    app_messages.utc = utc
    sendings.wrote(one.id, {mark_of(one.id, r.user) for r in chosen})


def message_views(app) -> None:  # type: ignore[no-untyped-def]
    """Two announcements of the last days, and who said they saw them: two people in three share their views."""
    lantern, store = app.state.admin_pages.lantern, app.state.runtime.messages
    people = [u.name for u in app.state.accounts.users() if "messages" in u.scopes]
    sharing = [name for number, name in enumerate(people) if number % 3 != 2]
    now = datetime.now(UTC)
    for name in sharing:
        store.share_views(name, True)
        store._handled["views"][name] = utc(now - timedelta(days=30))
    ask = {"kind": "answer", "choices": [{"id": f"c{n}", "label": w} for n, w in enumerate(("Yes", "No", "Maybe"), 1)]}
    friday = [{"kind": "paragraph", "runs": [{"text": "At eight, on the "}, {"text": "big screen", "bold": True}]}]
    for days, missed, line, more in (
        (5, 7, "The server is off on Sunday morning, for a new disk.", {"level": "important", "display": "poster"}),
        (2, 3, "Kart night on Friday?", {"display": "banner", "actions": [ask]}),
    ):
        if "actions" in more:
            more["rich"] = [{"kind": "heading", "runs": [{"text": line}]}, *friday]
        sent = now - timedelta(days=days)
        app_messages.utc = lambda sent=sent: utc(sent)
        body = plain_rich(more.get("rich", ())) or line
        kept = lantern.write_message(body, everyone=True, expires=utc(now + timedelta(days=9)), **more)
        app_messages.utc = utc
        for number, name in enumerate(sharing):
            seen = (sent + timedelta(minutes=37 * (number + 1) ** 2)).strftime("%Y-%m-%dT%H:%M:00Z")
            if number % missed != missed - 1:
                store.saw(name, [kept.id], seen)
                if "actions" in more and number % 4:
                    store.answer(name, kept.id, f"c{(number % 5) // 2 + 1}", seen)


def app_backups(app) -> None:  # type: ignore[no-untyped-def]
    """Made-up backups of the consoles' apps: random bytes behind the format's first ones, as a server sees them."""
    now = time.time()
    devices = {(d.user, d.device): d.id for d in app.state.accounts.devices()}
    for number, (user, device, homebrew, ago, size) in enumerate(
        (
            ("noah", "Living room", "org.example.tidewatch", 9 * 86400, 212_000),
            ("noah", "Travel Lite", "org.example.pocket-shelf", 3 * 86400, 1_640_000),
            ("noah", "Living room", "org.example.tidewatch", 2 * 86400, 236_000),
            ("noah", "Travel Lite", "org.example.tidewatch", 86400, 118_000),
            ("mia", TEXTS["kids_room"], "org.example.tidewatch", 5 * 3600, 96_000),
            ("noah", "Living room", "org.example.tidewatch", 7200, 241_000),
        )
    ):
        data = e2e.APP_MAGIC + bytes([number]) * 8 + os.urandom(size)
        app.state.accounts.app_backups.keep(
            user,
            AppBackup(
                backup_id=new_backup_id(),
                homebrew=homebrew,
                platform="switch",
                device_id=devices[(user, device)],
                device=device,
                created=utc(datetime.fromtimestamp(now - ago, UTC)),
                size=len(data),
                sha256=format_digest(sha256_hex(data)),
                encryption=AppEncryption(scheme=e2e.APP_SCHEME, key_id=(bytes([number]) * 8).hex()),
                # one older backup says nothing, as those sent before an app could say it
                parts=None if number == 0 else ["settings", "activity", "names", "covers", "profiles", "controls"],
                app_version=None if number == 0 else "1.5.0",
            ),
            data,
        )


def was(days: int, firmware: str, custom: str, shelf: str, *games: tuple[int, int, str]):  # type: ignore[no-untyped-def]
    """What the living room's console said so many days before, for its history: its versions and its games."""

    def changes(document, app_of):  # type: ignore[no-untyped-def]
        system = document["system"] | {"version": firmware, "custom": {"name": "atmosphere", "version": custom}}
        homebrew = [h | ({"version": shelf} if h["name"] == "Pocket Shelf" else {}) for h in document["homebrew"][:2]]
        apps = [app for game in games for app in app_of(*game)]
        return {"app": {"name": "Pocket Shelf", "version": shelf}, "system": system, "apps": apps, "homebrew": homebrew}

    return days, changes


PAST = (
    was(150, "22.1.0", "1.11.0", "2.5.0", (1, 131072, "2.1.0"), (5, 0, ""), (7, 0, "")),
    was(122, "22.1.0", "1.11.1", "2.5.0", (1, 131072, "2.1.0"), (5, 65536, "1.1.0"), (7, 0, "")),
    was(96, "23.0.0", "1.11.1", "2.6.0", (1, 131072, "2.1.0"), (5, 65536, "1.1.0"), (7, 0, "")),
    was(51, "23.0.1", "1.12.0", "2.6.0", (1, 131072, "2.1.0"), (4, 0, ""), (5, 65536, "1.1.0")),
    was(24, "23.0.1", "1.12.0", "2.6.0", (1, 196608, "3.0.0"), (4, 0, ""), (5, 65536, "1.1.0")),
)


def telemetry(app) -> None:  # type: ignore[no-untyped-def]
    """What made-up consoles say of themselves, as their apps would send it."""
    records, now = app.state.admin_pages.lantern.telemetry, datetime.now(UTC)
    devices = {(d.user, d.device): d.id for d in app.state.accounts.devices()}

    def week(back: int) -> str:
        year, number, _ = (now - timedelta(weeks=back)).isocalendar()
        return f"{year}-W{number:02d}"

    def app_of(number: int, code: int = 0, name: str = "") -> list[dict[str, object]]:
        title = f"0100ABCD{number:04X}0000"
        base: dict[str, object] = {"title_id": title, "app_id": title, "type": "base", "version_code": 0}
        if not code:
            return [base]
        update = {"title_id": title, "app_id": f"0100ABCD{number:04X}0800", "type": "update", "version_code": code}
        return [base, update | {"version_name": name}]

    def play(**weeks: tuple[int, ...]) -> dict[str, object]:
        titles = [
            {
                "title_id": f"0100ABCD{int(number[1:]):04X}0000",
                "weeks": {week(back): minutes for back, minutes in enumerate(times) if minutes},
            }
            for number, times in weeks.items()
        ]
        return {"first_week": week(7), "last_week": week(0), "partial": [week(0)], "titles": titles}

    shelf, watch = (
        ("org.example.pocket-shelf", "Pocket Shelf", "2.7.0"),
        ("org.example.tidewatch", "Tidewatch", "1.4.2"),
    )
    living = {
        "model": "switch-oled",
        "version": "23.0.1",
        "custom": {"name": "atmosphere", "version": "1.12.0"},
        "modules": [{"name": "Tidewatch agent", "version": "1.4.2"}],
    }
    for user, device, (homebrew, name, version), ago, refused, sections in (
        (
            "noah",
            "Living room",
            shelf,
            7200,
            [],
            {
                "system": living,
                "apps": [
                    *app_of(1, 196608, "3.0.0"),
                    *app_of(4),
                    *app_of(5, 65536, "1.1.0"),
                    *app_of(9, 131072, "2.0.0"),
                ],
                "homebrew": [
                    {
                        "id": "org.example.pocket-shelf",
                        "name": "Pocket Shelf",
                        "version": "2.7.0",
                        "build": 27,
                        "source": "server",
                    },
                    {
                        "id": "org.example.tidewatch",
                        "name": "Tidewatch",
                        "version": "1.4.2",
                        "build": 14,
                        "source": "server",
                    },
                    {"name": "Pocket Radio", "version": "0.6.0", "source": "manual"},
                ],
            },
        ),
        (
            "noah",
            "Living room",
            watch,
            5400,
            [],
            {"play": play(n1=(95, 340, 210, 0, 480, 610, 120, 60), n5=(45, 0, 130, 220, 90), n9=(0, 25, 0, 0, 0, 40))},
        ),
        (
            "noah",
            "Travel Lite",
            shelf,
            4 * 86400,
            ["homebrew", "play"],
            {"system": {"model": "switch-lite", "version": "22.1.0"}, "apps": [*app_of(4, 65536, "1.1.0"), *app_of(9)]},
        ),
        (
            "mia",
            TEXTS["kids_room"],
            watch,
            5 * 3600,
            ["apps", "homebrew"],
            {
                "system": {"model": "switch", "version": "23.0.1"},
                "play": play(n5=(150, 200, 180, 240, 90, 160, 210, 75)),
            },
        ),
    ):
        document = {
            "schema": 1,
            "consent": new_uid(),
            "uses": ["view", "statistics", "messages", "rankings", "history"],
            "rankings_accounts": 3,
            "history_days": 365,
            "refused": refused,
            "app": {"name": name, "version": version},
            **sections,
        }
        console = f"demo-{device.lower().replace(' ', '-')}-0123456789"[:22]
        past = PAST if device == "Living room" and "apps" in sections else ()
        for before, changes in (*past, (0, lambda *_: {})):
            records.now = lambda ago=ago, before=before: now - timedelta(days=before, seconds=ago)
            records.put(
                user,
                console,
                homebrew,
                document | changes(document, app_of),
                platform="switch",
                device=device,
                device_id=devices[(user, device)],
            )
    records.now = lambda: datetime.now(UTC)


def brews(app) -> None:  # type: ignore[no-untyped-def]
    """The homebrew this server offers, as made up as the rest."""
    for id_, name, version, build in (
        ("org.example.pocket-shelf", "Pocket Shelf", "2.7.0", 27),
        ("org.example.tidewatch", "Tidewatch", "1.4.2", 14),
    ):
        file = f"{id_.rsplit('.', 1)[-1]}.nro"
        package, ref = make_package(b"NRO0" + bytes(64), "nro", platform="switch", homebrew_id=id_, file_name=file)
        about = {"schema": 1, "id": id_, "platform": "switch", "kind": "app", "name": name, "author": "example"}
        entry = Homebrew.from_json(about | {"version": version, "build": build, "package": package.to_json()})
        app.state.runtime.projection.library.add_homebrew(entry, {entry.package.file: ref})


def club_play(number: int, sent: datetime) -> dict[str, object]:
    """Twelve weeks of a member of the club, the last one under way when it was sent."""
    weeks = []
    for back in range(11, -1, -1):
        year, week, _ = (sent - timedelta(weeks=back)).isocalendar()
        weeks.append(f"{year}-W{week:02d}")
    titles = []
    for game in range(1, 11):
        if (game + number) % 3 == 0:
            continue
        minutes = {w: (game * 37 + number * 53 + at * 71) % (420 - 30 * game) for at, w in enumerate(weeks)}
        if game in (2, 5, 8):  # what the club discovers these days
            minutes = {w: 0 if w in weeks[:8] else n + 40 for w, n in minutes.items()}
        minutes[weeks[-1]] //= 4
        titles.append({"title_id": f"0100ABCD{game:04X}0000", "weeks": {w: n for w, n in minutes.items() if n}})
    return {"first_week": weeks[0], "last_week": weeks[-1], "partial": [weeks[-1]], "titles": titles}


def fleet(app) -> None:  # type: ignore[no-untyped-def]
    """What the bridge would have counted since eleven weeks, for a shelf that a small club shares."""
    lantern, today = app.state.admin_pages.lantern, datetime.now(UTC).date()
    agent, shelf, watch = "Tidewatch agent", "Pocket Shelf", "Tidewatch"
    for back in range(79, 0, -1):
        if 40 <= back <= 41:  # the bridge was off
            continue
        grown = 79 - back
        total, quiet = 9 + grown // 6, 5 + grown // 20  # `quiet`: those that do not say their system
        newest, older = max(0, (grown - 58) // 5), max(3, 5 - grown // 22)
        counts = {
            ("consoles", "", ""): total,
            ("stale", "", ""): 1 if back % 30 > 20 else 0,
            ("firmware", "", "23.1.0"): newest,
            ("firmware", "", "23.0.1"): total - quiet - newest - older,
            ("firmware", "", ""): quiet,
            ("firmware", "", "22.1.0"): older,
            ("custom", "Atmosphère", "1.12.0"): max(1, total - quiet - older - 1),
            ("custom", "Atmosphère", "1.11.1"): older,
            ("custom", "", ""): quiet + 1,
            ("model", "Switch OLED", ""): total // 2,
            ("model", "Switch", ""): total - total // 2 - 1,
            ("model", "Switch Lite", ""): 1,
            ("app", shelf, "2.7.0"): total - 2,
            ("app", watch, "1.4.2"): total // 2,
            ("module", agent, "1.4.2"): total // 2,
        }
        said = total - quiet - 2
        for what, late in (("games", said // 2 + (back * 5 % 7) // 3), ("homebrew", said // 4 + back % 2)):
            counts |= {(what, "late", ""): late, (what, "current", ""): max(0, said - late)}
            counts[what, "unknown", ""] = quiet + 2
        app.state.runtime.counts.write(today - timedelta(days=back), {k: n for k, n in counts.items() if n or not k[2]})
    people = ("ines", "otto", "yuki", "lena", "marco", "sofia", "emil", "rosa", "hugo", "nora")
    for number, user in enumerate(people):
        app.state.accounts.create_user(user, presets.PRESETS["full"])
        ago = 41 * 86400 if user == "hugo" else number * 19 % 50 * 3600
        lantern.telemetry.now = lambda ago=ago: datetime.now(UTC) - timedelta(seconds=ago)
        device = ("Living room", "Handheld", "Bedroom")[number % 3]
        system = {
            "model": ("switch-oled", "switch", "switch-lite", "switch-oled")[number % 4],
            "version": ("23.1.0", "23.0.1", "23.1.0", "22.1.0", "23.0.1")[number % 5],
            "custom": {"name": "atmosphere", "version": "1.11.1" if number % 5 == 3 else "1.12.0"},
        }
        homebrew, name, version = (
            ("org.example.tidewatch", watch, "1.4.2" if number % 3 else "1.3.0")
            if number % 2
            else ("org.example.pocket-shelf", shelf, "2.7.0" if number % 4 else "2.6.1")
        )
        apps = []
        for n in range(1, 3 + number):
            title, latest = f"0100ABCD{n:04X}0000", GAMES[n - 1][3] if n <= len(GAMES) else 0
            apps.append({"title_id": title, "app_id": title, "type": "base", "version_code": 0})
            if code := latest if (number * n) % 3 else latest - 65536 if latest else 0:
                update = {"title_id": title, "app_id": f"{title[:13]}800", "type": "update", "version_code": code}
                apps.append(update | {"version_name": f"{1 + code // 131072}.{code // 65536 % 2}.0"})
        brewed = [
            {
                "id": "org.example.pocket-shelf",
                "version": "2.7.0" if number % 4 else "2.6.1",
                "build": 27 - (not number % 4),
            },
            {
                "id": "org.example.tidewatch",
                "version": "1.4.2" if number % 3 else "1.3.0",
                "build": 14 - (not number % 3),
            },
            {"name": "Pocket Radio", "version": "0.6.0", "source": "manual"},
        ][: 1 + number % 3]
        document = {"schema": 1, "consent": new_uid(), "refused": [], "apps": apps}
        document["uses"] = ["view", "statistics", *(["downloads"] if number % 5 != 4 else [])]
        document["uses"] += ["messages"] if number % 5 else []
        if number != 7:  # one keeps out of the rankings
            document["uses"].append("rankings")
            document["rankings_accounts"] = 3
        document["homebrew"] = brewed
        document |= {"app": {"name": name, "version": version}, "system": system}
        if user != "rosa":  # she kept the time played to herself
            document["play"] = club_play(number, datetime.now(UTC) - timedelta(days=41 if user == "hugo" else 0))
        app.state.accounts.issue(user, device, app.state.accounts.user(user).scopes)
        (held,) = app.state.accounts.devices(user)
        began = -1
        if number % 5 != 4:  # these have a history, which began on one day or another
            document["uses"].append("history")
            document["history_days"] = 365
            began = max(75 - 9 * number, 48) if number else 172
        for days in (*range(began, 0, -8), 0):
            back = max(timedelta(days=days), timedelta(seconds=ago))
            if days and days * 86400 <= ago:
                continue
            then = datetime.now(UTC) - back
            lantern.telemetry.now = lambda then=then: then
            older = "22.1.0" if days > 26 + 5 * number else min("23.0.1", str(system["version"]))
            past = {"system": system | {"version": older}} if days > number % 3 * 9 else {}
            if "play" in document:
                past["play"] = club_play(number, then)
            lantern.telemetry.put(
                user,
                f"demo-{user}-0123456789012345"[:22],
                homebrew,
                document | past,
                platform="switch",
                device=device,
                device_id=held.id,
            )
    lantern.telemetry.now = lambda: datetime.now(UTC)


def downloads(app) -> None:  # type: ignore[no-untyped-def]
    """When the newest versions came, and what the club downloaded since, as if the bridge had run for two months."""
    state, now, day = app.state.runtime, time.time(), 86400
    for number, (_, game, _, update, _) in enumerate(GAMES):
        came = now - (3 + 5 * number) * day
        for app_id in (f"0100ABCD{game:04X}0000", f"0100ABCD{game:04X}0800"):
            state.history._db.execute(
                "UPDATE arrivals SET time = ? WHERE app_id = ? AND version_code = ?",
                (came - (40 * day if app_id.endswith("0000") and update else 0), app_id, update * (app_id[-3] == "8")),
            )
    state.history._db.commit()
    begun = utc(datetime.fromtimestamp(now - 60 * day, UTC))
    state.diary._db.execute("UPDATE whole SET since = ?", (begun,))
    accounts = app.state.accounts
    accounts._db.execute("UPDATE devices SET created = ?", (begun,))
    accounts._db.commit()
    club = [device for device in accounts.devices() if device.user not in ("noah", "mia", "zoe")]
    for number, device in enumerate(club):
        for name, game, size, update, update_size in GAMES[: 3 + number]:
            if (number + game) % 3 == 0:
                continue
            code, ago = (update, 5 * game - 3 - number % 3) if update else (0, 5 * game + number)
            at, what = now - max(1, ago) * day + 3600 * number, f"0100ABCD{game:04X}0000"
            stamp, content = utc(datetime.fromtimestamp(at, UTC)), f"{what[:13]}{'8' if update else '0'}00"
            line = StoredActivity(
                new_activity_id(), device.user, "download", stamp, device.device, device.id, "switch", what
            )
            state.diary.add(dataclasses.replace(line, name=name), begun)
            held = (Content(content, code, ""),)
            part = "update" if update else "base"
            state.diary.sent(device.user, device.id, what, part, (update_size or size) * MB, held=held)
            state.diary.flush()
            state.diary._db.execute(
                "UPDATE sent SET last = ? WHERE seq = (SELECT MAX(seq) FROM sent)",
                (utc(datetime.fromtimestamp(at + 600, UTC)),),
            )


def own_network(app, user: str) -> None:  # type: ignore[no-untyped-def]
    """A month of evenings of downloads, for the page Activity of an account."""
    diary, end = app.state.runtime.diary, int(time.time() // 3600) * 3600
    for n, device in enumerate(app.state.accounts.devices(user)):
        app.state.runtime.network._usual[f"device:{device.id}"] = Usual((11 - 4 * n) * MB, 40, end)
        for back in range(1, 28 * 24):
            at = end - back * 3600
            if (at // 3600 % 24) not in (0, 1, 17, 18, 19, 20, 21, 22, 23) or (at // 3600 * 5 + n * 3) % 7 < 5:
                continue
            busy, slow = 60 + 60 * (at // 3600 * 7 % 5), at // 86400 % 6 == 1
            for minute in range(max(1, busy // 60)):
                rate = (10 - 4 * n) * MB * (0.4 if slow else 0.9)
                held = "others" if slow else "server" if at // 3600 % 31 == 0 else "free"
                diary.took(at + minute * 60, [(user, device.id, device.device, Took(int(rate * 60), 60.0, held))])


def activity(app) -> None:  # type: ignore[no-untyped-def]
    """Two weeks of made-up traffic and a journal, for the Activity and Journal pages."""
    history = app.state.runtime.history
    now = time.time()
    day = 86400.0
    machines = (
        ("device:living", "Living room (noah)", "192.168.1.20", "Lantern/0.5", 1.0),
        ("device:travel", "Travel Lite (noah)", "192.168.1.31", "Lantern/0.5", 0.35),
        ("device:kids", "Kids room (mia)", "192.168.1.44", "Lantern/0.5", 0.6),
        ("addr:192.168.1.77", "", "192.168.1.77", "Mozilla/5.0", 0.1),
    )
    for back in range(13, -1, -1):
        wave = 0.25 + 0.75 * ((back * back * 3 + back) % 11) / 10
        deltas = []
        for key, label, address, agent, weight in machines:
            count = int(120 * wave * weight)
            if not count:
                continue
            deltas.append(
                Delta(
                    key,
                    label,
                    address,
                    agent,
                    now - back * day - 3600,
                    now - back * day,
                    count,
                    int(count * 38 * MB * wave),
                    1 if back in (11, 4) and weight > 0.5 else 0,
                )
            )
        history.add(deltas, day=time.strftime("%Y-%m-%d", time.gmtime(now - back * day)))
    hour = 3600.0
    for ago, kind, subject, detail, actor in (
        (13 * day, "started", "", "0.5.0", ""),
        (9 * day, "paired", "noah", "Living room", "maya"),
        (9 * day - 600, "paired", "noah", "Travel Lite", "maya"),
        (7 * day, "paired", "mia", TEXTS["kids_room"], "maya"),
        (5 * day, "settings", "", "Name: Living room", "maya"),
        (3 * day, "source_down", "games", "the folder cannot be read", ""),
        (3 * day - 300, "source_up", "games", "", ""),
        (2 * day, "update", "", "0.5.1", ""),
        (26 * hour, "scan", "games", "+2 ~1 -0", ""),
        (9 * hour, "account_changed", "mia", "Rating limit", "theo"),
        (2 * hour, "scan", "games", "+1 ~0 -0", ""),
    ):
        history.event(kind, subject, detail, now=now - ago, actor=actor)


def slowed_weeks(app) -> None:  # type: ignore[no-untyped-def]
    """Five months of what slowed the consoles: a club whose network got better, and cards that did not."""
    for back in range(22, 0, -1):
        if back == 15:
            continue  # too few answers that week
        causes = {"place": 5 if back > 9 else 2, "way": 1 + back % 3, "card": 2 + back % 2, "signal": 1}
        causes |= {"line": 2 if back > 16 else 0, "fine": 3 if back > 9 else 7}
        kept = {cause: count for cause, count in causes.items() if count}
        app.state.runtime.counts.write_slowed(speeds_page.this_week() - timedelta(weeks=back), kept)


def shared_speeds(app, taking) -> None:  # type: ignore[no-untyped-def]
    """What some of the consoles that download say of it: a club whose network is short, a few old cards, and homes."""
    records, today = app.state.admin_pages.lantern.telemetry, datetime.now(UTC).date()
    clients, now = app.state.runtime.traffic.clients, time.time()
    kinds = (
        ("192.168.20.7", "wifi", 3, "card", 14, 3_100_000, {"network": 12}),
        ("192.168.1.21", "wifi", 3, "card", 11, 8_700_000, {"network": 10}),
        ("192.168.20.8", "wifi", 2, "card", 9, 2_600_000, {"network": 8}),
        ("192.168.1.22", "wired", None, "card", 12, 14_000_000, {"storage": 9}),
        ("192.168.20.9", "wifi", 3, "internal", 6, 3_400_000, {"network": 5}),
        ("192.168.1.23", "wifi", 1, "card", 8, 2_100_000, {"network": 7}),
        ("192.168.1.24", "wired", None, "card", 21, 13_000_000, {"storage": 17, "processing": 2}),
        ("203.0.113.9", "wifi", 3, "internal", 5, 9_200_000, {"network": 5}),
        ("192.168.20.10", "wifi", 3, "card", 7, 2_900_000, {"network": 6, "busy": 1}),
        ("192.168.1.25", "wired", None, "internal", 16, 34_000_000, {}),
        ("192.168.1.26", "wifi", 2, "card", 2, 7_800_000, {"network": 2}),
    )
    for n, (device, (address, link, bars, storage, downloads, rate, slowed)) in enumerate(
        zip(taking, kinds, strict=False)
    ):
        clients[f"device:{device.id}"] = Client(f"device:{device.id}", address, "", now, now, label=device.device)
        group = {"link": link, "storage": storage, "downloads": downloads, "rate": rate, "slowed_by": slowed}
        weeks = [week_of(today - timedelta(weeks=back)) for back in (3, 0)]
        records.put(
            device.user,
            f"speeds-of-console-{n:06d}",
            "org.example.pocket-shelf",
            {
                "schema": 1,
                "consent": new_uid(),
                "uses": ["view", "statistics"],
                "refused": [],
                "app": {"name": "Pocket Shelf", "version": "2.7.0"},
                "transfers": {
                    "first_week": weeks[0],
                    "last_week": weeks[1],
                    "groups": [group | ({"bars": bars} if bars is not None else {})],
                },
            },
            platform="switch",
            device=device.device,
            device_id=device.id,
        )


def network(app, state: str) -> None:  # type: ignore[no-untyped-def]
    """A made-up quarter of downloads, and last minutes held back by `state` (DEMO_NETWORK), for the page Network."""
    net = app.state.runtime.network
    devices = [device for device in app.state.accounts.devices() if not device.suspended]
    if not devices:
        return
    end = int(time.time() // 60) * 60
    speeds = [(4 + (7 * n + 3) % 11 / 2) * MB for n in range(len(devices))]  # as a Switch does by Wi-Fi
    taking = devices[: max(4, int(len(devices) * 0.7))]
    net.line = int(sum(speeds[: len(taking)]) * 0.8)  # and a line a little short for them

    def span(seconds: int, load: float, what: str, consoles: int) -> Span:
        """`load`: how much of the line is taken."""
        sent = int(net.line * load * seconds)
        waits = {"line": (0.02, 0.01, 0.05, 0.02), "shop": (0.02, 0.01, 0.05, 0.66), "bridge": (0.38, 0.12, 0.12, 0)}
        waits["cold"] = waits["shop"]
        held = 0.62 if what == "limit" else 0.0
        wait, decide, disk, shop = waits.get(what, (0.02, 0.01, 0.06, 0.03))
        spent = consoles * seconds * 0.8
        first, asked = Times(), Times()
        for n in range(max(1, consoles)):
            first.note(0.03 + 0.2 * (n % 9 == 0) + shop / 2)
            asked.note(0.24 if what == "bridge" else 0.002 + 0.01 * (n % 11 == 0))
        return Span(
            seconds=seconds, requests=max(1, sent // (400 * MB)), sent=sent, busy=0.0, peak=net.line * load,
            consoles=consoles, wait=spent * wait, decide=spent * decide, disk=spent * disk, shop=spent * shop,
            send=spent * (1 - wait - decide - disk - shop - held), held=spent * held, cut=consoles // 6,
            source=int(what in ("shop", "cold")),
            cpu=seconds * (0.97 if what == "bridge" else 0.06 + 0.35 * load), remote=int(sent * 0.62),
            read=int(sent * (0.71 if what == "cold" else 0.11)), reading=seconds * 0.2,
            again=int(sent * (0.4 if what == "cold" else 0.018)), first=first, asked=asked,
            states={what if sent > 8 * MB else "quiet": max(1, seconds // 60)},
        )  # fmt: skip

    rows, left_each_day = [], dict[int, int]()
    for step, count in ((86400, 90), (3600, 168), (60, 1440)):
        last = end // step * step
        for back in range(count, 0, -1):
            at = last - back * step
            if at // 86400 % 31 == 12 and step == 86400:
                continue  # the bridge was off that day
            wave = 0.5 + 0.5 * math.sin((at / 3600 % 24 - 14) / 24 * 2 * math.pi)  # the evening
            load = (0.12 + 0.88 * wave**2) * (0.85 + 0.15 * ((at // 86400 * 5) % 7) / 6)
            if step == 86400:
                load = 0.2 + 0.4 * ((at // 86400 * 5) % 7) / 6
            what = "line" if load > 0.8 else "shop" if at // 3600 % 29 == 0 else "consoles"
            whole = span(step, load, what, max(1, int(load * len(devices))))
            if step != 60:  # the minutes are of an evening that is full, the days are not
                whole.sent, whole.remote, whole.read = (n // 24 for n in (whole.sent, whole.remote, whole.read))
            if step == 86400:
                left_each_day[at] = whole.sent
            rows.append((step, at, "all", "", *whole.row()))
            if step != 60:
                for key, part in (("192.168.1.0/24", 0.55), ("192.168.20.0/24", 0.3), ("203.0.113.0/24", 0.15)):
                    one = Span(sent=int(whole.sent * part), consoles=max(1, round(whole.consoles * part)))
                    rows.append((step, at, "net", key, *one.row()))
                for source, part in (("games", 0.38), ("shop", 0.62)):
                    one = Span(sent=int(whole.sent * part), consoles=max(1, round(whole.consoles * part)))
                    rows.append((step, at, "source", source, *one.row()))
    for n, device in enumerate(devices):
        key, busy = f"device:{device.id}", 600.0 + 97 * (n * 7 % 13)
        net._usual[key] = Usual(speeds[n], 40, end)
        one = Span(sent=int(speeds[n] * busy), busy=busy, requests=3)
        rows.append((60, end - 7200, "console", key, *one.row()))
    load = {"line": 0.96, "bridge": 0.7, "shop": 0.3, "cold": 0.45, "limit": 0.5, "quiet": 0.0}.get(state, 0.55)
    part = min(1.0, net.line * load / sum(speeds[: len(taking)]))
    for back in range(12, 0, -1):
        minute = Minute(end - back * 60, 0.0, 0.0, state=state, where="Club" if state == "shared" else "")
        minute.spans[ALL] = span(60, load, state, len(taking))
        if load:
            minute.spans["source", "shop"] = Span(shop=60.0)
            for n, device in enumerate(taking):
                machine, slow = f"device:{device.id}", 0.3 if state == "console" and n == 1 else part
                minute.spans["console", machine] = Span(sent=int(speeds[n] * slow * 60), busy=60.0, seconds=60.0)
                minute.who["net", "192.168.1.0/24"] = {f"device:{one.id}" for one in taking}
        net._recent.append(minute)
    if load:
        net._open = {f"device:{device.id}": [1, time.monotonic()] for device in taking}
        app.state.runtime.traffic._buckets.update(
            {int(time.time()) + n: [12, int(net.line * load)] for n in range(3600)}
        )
    if state == "limit":  # what the pacing says of them, for as long as the page is looked at
        pacer = app.state.runtime.pacer
        for n, device in enumerate(taking):
            share = pacer.turn(f"device:{device.id}", "", "", 1 << 30)._share
            share.held, share.held_by, share.allowed = math.inf, "place" if n % 3 == 1 else "total", 20 * MBPS
    net._write((_PUT, rows))
    app.state.runtime.history._db.execute("DELETE FROM days")  # those of `activity` are of consoles nobody paired
    parts = [1 / (n + 1.4) for n in range(len(devices))]
    for at, sent in left_each_day.items():
        took = [
            Delta(
                f"device:{device.id}",
                device.device,
                "192.168.1.20",
                "Lantern/0.5",
                at,
                at + 60,
                40,
                int(sent * part),
                0,
            )
            for device, part in zip(devices, (part / sum(parts) for part in parts), strict=True)
        ]
        app.state.runtime.history.add(took, day=time.strftime("%Y-%m-%d", time.gmtime(at)))
    shared_speeds(app, taking)
    slowed_weeks(app)
    runtime, records = app.state.runtime, app.state.admin_pages.lantern.telemetry
    told = partial(network_page.told, speeds_page.Reader(), records, runtime.network, runtime.traffic)
    speeds_page.weekly(records, runtime.counts, told)()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        application = build(Path(directory))
        print("ready", flush=True)
        uvicorn.run(application, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
