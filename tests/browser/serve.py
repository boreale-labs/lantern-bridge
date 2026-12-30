"""A bridge for the browser tests: fake titles, an administrator already made, no network (no Atlas).

python tests/browser/serve.py PORT   (prints "ready" once the library is indexed)
"""

from __future__ import annotations

import sys
import tempfile
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import uvicorn
from lantern.server.accounts import utc
from lantern.server.activity import StoredActivity, new_activity_id
from lantern.server.title_requests import StoredRequest
from lantern.telemetry import week_of
from lantern.uid import new_uid

from lantern_bridge import compress, outbox
from lantern_bridge.admin import presets
from lantern_bridge.api.rights import MEMBER_RIGHTS
from lantern_bridge.app import make_app
from lantern_bridge.config import (
    AccountPages,
    ApiPlan,
    Config,
    FeedsPlan,
    FolderSource,
    MailPlan,
    SitesPlan,
    TelemetryPlan,
)
from lantern_bridge.history import Delta
from lantern_bridge.mail import person_of
from lantern_bridge.mail.store import COMPLAINT, REFUSED
from lantern_bridge.network import _PUT, ALL, Minute, Span
from lantern_bridge.notices import ACCOUNT, MAIL, Reader
from lantern_bridge.shares import GAMES, Share

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import demo_homebrew  # type: ignore[import-not-found]

PASSWORD = "correct horse battery staple"
TITLES = {"Aurora Quest": "0100AAAA00000000", "Night Harbor": "0100BBBB00000000", "Kite Race": "0100CCCC00000000"}


def build(root: Path):  # type: ignore[no-untyped-def]
    games = root / "games"
    games.mkdir(parents=True)
    for name, title_id in TITLES.items():
        (games / f"{name} [{title_id}][v0].nsp").write_bytes(name.encode() * 64)
    # A folder open to changes, the keys, and a stand-in for nsz that makes nothing: Convert… is on the page and a
    # conversion fails at once (which lights a dot in the menu).
    (root / "state").mkdir()
    (root / "state" / "prod.keys").write_text("master_key_00 = 00\n")
    tool = root / "nsz.py"
    tool.write_text("import sys\nsys.exit(0)\n")
    compress.find_tool = lambda: str(tool)
    config = Config(
        uid=new_uid(),
        name="Browser tests",
        atlas=False,
        tls_spki="3f9a1c07b2e455d0" + "ab" * 24,
        sources=[FolderSource("games", games, writable=True)],
        telemetry=TelemetryPlan(rankings_accounts=1),
        account_pages=AccountPages(activity_days=60),  # four whole weeks whatever the day
        # on, for its pages; nobody listens there, and no message can leave this machine
        mail=MailPlan(True, "smtp", "bridge@example.org", site="https://bridge.example.org", host="127.0.0.1", port=9),
        api=ApiPlan(enabled=True, lan_only=False, member_rights=tuple(MEMBER_RIGHTS)),
        feeds=FeedsPlan(enabled=True),
        sites=SitesPlan(True, ("https://games.example.org",)),
    )
    outbox.HOLD = 3.0  # the tests wait for it
    app = make_app(config, root / "state", run=False)
    store = app.state.admin
    assert store.create(store.setup_code() or "", "boss", PASSWORD, app.state.accounts) is None
    app.state.runtime.cycle(batch=50)
    demo_homebrew.fill(app, "save-lagoon", "root-kit-bag")
    for name in ("noah", "mia"):  # one for each width of the accounts' own pages
        person = person_of(app.state.accounts.create_user(name, presets.PRESETS["full"]))
        app.state.mail.store.tie(person, f"{name}@example.org", "en", time.time())
        with app.state.mail.store._write() as db:  # a link known beforehand, as under a message
            db.execute("INSERT INTO stops VALUES (?, ?, ?)", (f"stop-{name}", person.name, person.created))
    for n in range(30):  # enough of them for a second page
        app.state.accounts.create_user(f"guest{n:02d}", presets.PRESETS["guest"])
    stops = {"noah": COMPLAINT, "mia": REFUSED, "guest10": REFUSED, "guest11": COMPLAINT}  # addresses that stopped
    for name, why in stops.items():
        person, now = person_of(app.state.accounts.user(name)), time.time()
        if name.startswith("guest"):
            app.state.mail.store.tie(person, f"{name}@example.org", "en", now)
        with app.state.mail.store._write() as db:
            app.state.mail.store._halt(db, (person.name, person.created), why, now + 1, now + 1)
    for n in (20, 21, 22):  # a message to many also goes to them by e-mail
        user = app.state.accounts.update_user(f"guest{n}", scopes=(*presets.PRESETS["guest"], "messages"))
        app.state.mail.store.tie(person_of(user), f"guest{n}@example.org", "en", time.time())
        app.state.notices.set(Reader(ACCOUNT, user.name, user.created), "message", MAIL, True)
    for n in range(23, 30):  # with the others, more than a message names under it
        app.state.accounts.update_user(f"guest{n}", scopes=(*presets.PRESETS["guest"], "messages"))
    tokens = app.state.accounts.tokens  # one of the bridge, one that never ends, one of an account
    tokens.create("Status screen", ["status.read", "library.read"], made_by="boss")
    endless, _ = tokens.create("Nightly job", ["status.read", "files.delete"], made_by="boss", days=None)
    if (one := tokens.find(endless)) is not None:
        tokens.note(one, "192.168.1.9")
    owner = app.state.accounts.user("guest07")
    tokens.create("Shelf", ["library.read"], made_by="guest07", owner=owner, member_rights=tuple(MEMBER_RIGHTS))
    app.state.accounts.issue("guest07", "Travel console", presets.PRESETS["guest"])
    history = app.state.runtime.history
    for n in range(4):  # enough lines for a search, of several families
        history.event("account_added", f"guest{n:02d}", actor="boss")
        history.event("signin_blocked", detail="too many wrong passwords")
    history.event("settings", detail="saved")
    sent = app.state.runtime.traffic.begin("192.0.2.7", "GET", "/api/lantern/v1/apps", None)
    app.state.runtime.traffic.sent(sent, 4096)  # the last day has something to draw
    app.state.runtime.traffic.end(sent, "")
    play_time(app)
    mirrors(app)
    copies(app)
    linked(app)
    devices = app.state.accounts.devices()
    downloads(app.state.runtime.network, devices)
    now = time.time()
    history.add(Delta(f"device:{d.id}", d.device, "192.0.2.7", "", now, now, 9, 15_000_000_000, 0) for d in devices)
    asks = app.state.runtime.asks  # one game two people ask for, one asked for alone, one declined
    for number, (user, name) in enumerate(
        (("noah", "Lighthouse Letters"), ("mia", "Lighthouse Letters"), ("noah", "Gale Riders"), ("mia", "Moss Maze"))
    ):
        title = f"0100DDDD{len(name):04X}0000"
        asks.add(StoredRequest(f"ask{number}", user, "switch", title, "open", utc(), name=name))
    app.state.admin_pages.lantern.answer_request("ask3", "declined", "It is not sold any more.")
    return app


def mirrors(app) -> None:  # type: ignore[no-untyped-def]
    """A machine that asks to be a mirror, and one that is."""
    found = app.state.mirrors
    for n, name in enumerate(("Mirror at the club", "Mirror of a friend")):
        app.state.accounts.issue("guest01", name, presets.PRESETS["guest"])
        device = next(d for d in app.state.accounts.devices("guest01") if d.device == name)
        said = {"schema": 1, "url": f"https://mirror{n}.example.org/api/mirror", "room": 1 << 40, "load": "low"}
        found.note(device, "192.0.2.9", said, uid="0" * 32, key="", hidden=lambda _platform, _title: False)
        if n:
            found.set(device.id, "on")
            found.listened(device.id)


def copies(app) -> None:  # type: ignore[no-untyped-def]
    """A bridge that leaves its copies here, and still answers."""
    left, name = app.state.deposits, "Bridge of a friend"
    app.state.accounts.issue("guest01", name, presets.PRESETS["guest"])
    device = next(d for d in app.state.accounts.devices("guest01") if d.device == name)
    said = {"schema": 1, "uid": "1" * 32, "machine": "2" * 16, "number": 0, "name": name, "key": "", "version": "1"}
    left.note(device, {**said, "address": "https://friend.example.org"}, uid="0" * 32, name="Test shelf")
    left.set(device.id, "on").heard = float("inf")  # it never goes silent
    (left.folder / device.id).mkdir(parents=True)
    (left.folder / device.id / f"copy-{int(time.time())}-{'a' * 64}.age").write_bytes(b"sealed")


def linked(app) -> None:  # type: ignore[no-untyped-def]
    """Another bridge, given two games, which asks for the third."""
    name = "Holiday home"
    app.state.runtime.shares.keep(
        Share("holiday-home", name, what=GAMES, titles=frozenset(sorted(TITLES.values())[:2]), friend=False)
    )
    app.state.accounts.create_user("holiday-home", presets.PRESETS["guest"])
    wished = StoredRequest("ask-bridge", "holiday-home", "switch", TITLES["Kite Race"], "open", utc(), name="Kite Race")
    app.state.runtime.asks.add(wished)


def downloads(network, devices) -> None:  # type: ignore[no-untyped-def]
    """A line that has been full for a while, for the page of the network."""
    network.line, end = 40_000_000, int(time.time() // 60) * 60
    for back in range(30, 0, -1):
        minute = Minute(end - back * 60, 0.0, 0.0, state="line")
        whole = Span(seconds=60, requests=9, sent=2_300_000_000, consoles=4, send=200, disk=20, shop=9, wait=5, cpu=20)
        whole.remote, whole.read, whole.again, whole.states = 900_000_000, 90_000_000, 9_000_000, {"line": 1}
        whole.first.note(0.1)
        whole.asked.note(0.01)
        minute.spans = {ALL: whole, ("net", "192.0.2.0/24"): whole, ("source", "games"): whole}
        for device in devices:
            minute.spans["console", f"device:{device.id}"] = Span(seconds=60, sent=500_000_000, busy=60)
        network._recent.append(minute)
        network._write((_PUT, [(60, minute.at, *key, *span.row()) for key, span in minute.spans.items()]))


#: What that console measured of its downloads: a card slower than its Wi-Fi.
SPEEDS = {"link": "wifi", "bars": 3, "storage": "card", "downloads": 12, "rate": 8_400_000, "slowed_by": {"storage": 9}}


def play_time(app) -> None:  # type: ignore[no-untyped-def]
    """A console with a history, its time played and what it downloaded, for the pages of the statistics."""
    today = datetime.now(UTC).date()
    weeks = [week_of(today - timedelta(weeks=back)) for back in range(11, -1, -1)]
    device, scopes = "The console of the big living room", app.state.accounts.user("noah").scopes
    app.state.accounts.issue("noah", device, scopes)
    (held,) = app.state.accounts.devices("noah")
    titles = [{"title_id": t, "weeks": {w: 90 + 60 * n for n, w in enumerate(weeks)}} for t in TITLES.values()]
    records, consent = app.state.admin_pages.lantern.telemetry, new_uid()
    for ago, version in ((20, "22.1.0"), (0, "23.0.1")):
        records.now = lambda ago=ago: datetime.now(UTC) - timedelta(days=ago)
        records.put(
            "noah",
            "browser-tests-0123456789",
            "org.example.shelf",
            {
                "schema": 1,
                "consent": consent,
                "uses": ["view", "statistics", "messages", "rankings", "downloads", "history"],
                "rankings_accounts": 1,
                "history_days": 365,
                "refused": [],
                "app": {"name": "Shelf", "version": "1.0.0"},
                "system": {"version": version},
                "play": {"first_week": weeks[0], "last_week": weeks[-1], "partial": [weeks[-1]], "titles": titles},
                "transfers": {"first_week": weeks[-4], "last_week": weeks[-1], "groups": [SPEEDS]},
            },
            platform="switch",
            device=device,
            device_id=held.id,
        )
    records.now = lambda: datetime.now(UTC)
    taken = StoredActivity(
        new_activity_id(), "noah", "download", utc(datetime.now(UTC)), device, held.id, "switch", TITLES["Kite Race"]
    )
    diary = app.state.runtime.diary
    diary.add(taken, held.created)
    diary._db.execute("UPDATE whole SET since = ?", (utc(datetime.now(UTC) - timedelta(days=60)),))
    for title_id in TITLES.values():
        at = utc(datetime.now(UTC) - timedelta(days=14))
        diary.add(replace(taken, id=new_activity_id(), time=at, title_id=title_id), utc(datetime.now(UTC)))
    records.store.keep_rankings(None)  # those of the first look at the library, before anybody agreed
    app.state.admin_pages.lantern.rankings()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        application = build(Path(directory))
        application.state.runtime.postman.start()
        application.state.webhooks.start()
        built = application._build

        def build_again(config, shell):  # type: ignore[no-untyped-def]
            """The settings saved from the pages make another server, which looks at the library and sends what waits
            as this one did."""
            new = built(config, shell)
            new.state.runtime.cycle(batch=50)  # and has the library, as after a first pass
            new.state.runtime.postman.start()
            return new

        application._build = build_again
        print("ready", flush=True)
        uvicorn.run(application, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
