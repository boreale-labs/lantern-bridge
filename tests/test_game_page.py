# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of one game: where it stands on a person's consoles and what it takes, for them; how much it is asked for
and where it is, for an operator, who is never told by whom."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from lantern.models import RatingCap
from lantern.server.accounts import Device
from lantern.server.line import QueuePlace
from lantern.sync import Item, ms

from lantern_bridge.account import game
from lantern_bridge.admin import presets, title_page
from lantern_bridge.atlas import Atlas
from lantern_bridge.catalog import FileInfo, TitleInfo
from lantern_bridge.conditions import Log
from lantern_bridge.config import FolderSource, TelemetryPlan
from lantern_bridge.fleet import Held
from lantern_bridge.telemetry import Item as Told
from lantern_bridge.telemetry import Sheet
from test_account_pages import _bridge, _console, _operator, _pair, _signed
from test_admin import _colleague
from test_package import NCA, pfs0
from test_telemetry import _send

GAME, UPDATE, OTHER = "0100ABCD00020000", "0100ABCD00020800", "0100ABCD00030000"
DLC = ("0100ABCD00021001", "0100ABCD00021002")
PAGE = f"/account/game?platform=switch&title_id={GAME}"
SHEET = f"/admin/library/{GAME}"
MB = 1 << 20


def _file(kind: str, app_id: str, version: int, size: int, **more: Any) -> FileInfo:
    name = f"{app_id}-{version}"
    sha256 = more.pop("sha256", f"{abs(hash(name)):016x}" * 4)
    return FileInfo("games", name, name, size, sha256, kind, version, app_id, "nsp", True, **more)


def _title(*files: FileInfo) -> TitleInfo:
    return TitleInfo(GAME, "Moss Garden", list(files))


class NoDates:
    def arrival(self, app_id: str, code: int) -> float | None:
        return None


def _offer(*files: FileInfo) -> game.Offer:
    return game.offer(_title(*files), [], NoDates())  # type: ignore[arg-type]


def _device(name: str) -> Device:
    return Device(
        id=f"d_{name}", token_hash="", user="lea", device=name, scopes=("library",), created="2026-12-01T00:00:00Z"
    )


def _says(name: str, *apps: tuple[str, int]) -> Item:
    value: Any = {"device": name, "platform": "switch", "apps": [{"app_id": a, "version_code": v} for a, v in apps]}
    return Item(f"d_{name}", "2026-12-20T00:00:00.000Z", value)


FULL = (
    _file("base", GAME, 0, 500 * MB, system="9.0.0", system_exact=True),
    _file("update", UPDATE, 65536, 40 * MB),
    _file("update", UPDATE, 131072, 60 * MB, system="18.1.0", version_name="1.2.0"),
    *(_file("dlc", app_id, 0, 10 * MB) for app_id in DLC),
)


def test_a_console_takes_the_newest_of_each_part() -> None:
    offer = _offer(*FULL)
    assert [(p.kind, p.count, p.version, p.size // MB) for p in offer.parts] == [
        ("base", 1, "v0", 500),
        ("update", 1, "1.2.0", 60),
        ("dlc", 2, "", 20),
    ]
    assert offer.size == offer.room == 580 * MB and not offer.exact  # a package does not say what it takes installed
    assert (offer.system, offer.system_exact, offer.code) == ("18.1.0", False, 131072)
    assert offer.update is not None and offer.update.room == 60 * MB
    assert [kind for kind, _, _ in offer.shares] == ["base", "update", "dlc"]


def test_an_update_the_game_already_holds_is_not_counted() -> None:
    offer = _offer(_file("base", GAME, 131072, 700), _file("update", UPDATE, 65536, 40))
    assert [p.kind for p in offer.parts] == ["base"] and offer.update is None


def test_a_file_nobody_can_take_is_not_offered() -> None:
    assert _offer(_file("base", GAME, 0, 5, sha256=None)).parts == ()


def test_each_console_by_what_there_is_to_do() -> None:
    names = ["Attic", "Bedroom", "Club", "Den", "Garage", "Hall", "Kitchen"]
    waits = QueuePlace(state="waiting", position=3, wait=600)
    on = game.consoles(
        GAME,
        _offer(*FULL),
        [_device(n) for n in names],
        [("d_Bedroom", _told(Told(GAME, "Moss Garden", "1.0.0", newer="1.2.0", known=True, addons=2, minutes=90)))],
        [
            _says("Attic", (GAME, 131072), *((d, 0) for d in DLC)),
            _says("Bedroom", (GAME, 131072)),  # what its app said to the telemetry goes first
            _says("Club", (GAME, 131072), (DLC[0], 0)),
            _says("Den", (OTHER, 0)),
            _says("Garage", (GAME, 0)),
        ],
        names={131072: "1.2.0"},
        platform={"d_Hall"},
        coming={"d_Hall"},
        places={"d_Garage": (True, waits)},
    )
    assert [(c.name, c.version, c.late, c.lacks, c.coming) for c in on.rows] == [
        ("Garage", "v0", True, 2, False),
        ("Bedroom", "1.0.0", True, 0, False),
        ("Hall", None, False, 0, True),
        ("Club", "1.2.0", False, 1, False),
        ("Attic", "1.2.0", False, 0, False),
    ]
    # Kitchen is no console that anybody knows of: it is not said to hide what it has
    assert (on.have, len(on.late), on.without, on.silent) == (4, 2, 1, 1)


def _told(*games: Told) -> Sheet:
    return Sheet([], games=list(games), listed=True, weeks=4)


def test_a_thousand_consoles_are_not_a_thousand_lines() -> None:
    devices = [_device(f"n{n:04}") for n in range(1000)]
    on = game.consoles(
        GAME,
        _offer(*FULL),
        devices,
        [],
        [_says(d.device, (GAME, 0 if n == 900 else 131072)) for n, d in enumerate(devices)],
        names={},
        platform=(),
    )
    assert on.shown[0].name == "n0900"  # the one with something to do, wherever it was
    assert (len(on.shown), len(on.folded), on.more) == (game.SHOWN, game.UNFOLDED, 1000 - game.SHOWN - game.UNFOLDED)


def test_which_game_an_application_is_of() -> None:
    assert [game.title_of(i) for i in (GAME, UPDATE, DLC[1])] == [GAME] * 3
    assert game.title_of("dev.example.brew") is None and game.title_of("") is None


def _sync(app: Any, browser_user: str, device: str, *apps: tuple[str, int]) -> None:
    store = app.state.accounts.sync
    ident = next(d.id for d in app.state.accounts.devices(browser_user) if d.device == device)
    item = Item(ident, ms(datetime.now(UTC)), _says(device, *apps).value)
    generation, _, _ = store.read(browser_user, "installed", None)
    store.merge(browser_user, "installed", generation, [item], if_match=None, now=datetime.now(UTC), skew=300)


def _library(tmp_path: Path) -> Any:
    games = tmp_path / "games"
    games.mkdir()
    (games / f"Moss Garden [{UPDATE}][v65536].nsp").write_bytes(b"update")
    (games / f"Moss Garden DLC [{DLC[0]}][v0].nsp").write_bytes(b"dlc")
    app = _bridge(tmp_path)
    app.state.runtime.cycle(batch=50)
    return app


def test_the_page_answers_first(tmp_path: Path) -> None:
    app = _library(tmp_path)
    lea = _signed(app)
    assert "On this server" in lea.get(PAGE).text and "On your consoles" not in lea.get(PAGE).text
    _pair(app, "lea", "Living room", ("library",))
    _sync(app, "lea", "Living room", (GAME, 0))
    page = lea.get(PAGE).text
    assert "Update to install on Living room" in page and "1 DLC to add" in page
    assert "What this server has" in page and "for the update alone: 6\u00a0B" in page
    _sync(app, "lea", "Living room", (GAME, 65536), (DLC[0], 0))
    page = lea.get(PAGE).text
    assert "Up to date on Living room" in page and "DLC to add" not in page
    _sync(app, "lea", "Living room", (OTHER, 0))
    assert "None of your consoles has it." in lea.get(PAGE).text


def test_a_person_is_shown_only_their_own_consoles(tmp_path: Path) -> None:
    app = _library(tmp_path)
    app.state.accounts.update_user("zoe", scopes=app.state.accounts.user("lea").scopes)
    _pair(app, "zoe", "Secret attic", ("library",))
    _sync(app, "zoe", "Secret attic", (GAME, 0))
    assert "Secret attic" in _signed(app, "zoe").get(PAGE).text
    page = _signed(app).get(PAGE).text
    assert "Secret attic" not in page and "On your consoles" not in page


def test_an_age_limit_hides_the_consoles_that_have_it_too(tmp_path: Path) -> None:
    app = _library(tmp_path)
    _pair(app, "lea", "Living room", ("library",))
    _sync(app, "lea", "Living room", (GAME, 0))
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=7, unrated="hide"))
    lea = _signed(app)
    absent = GAME.replace("0002", "0009")
    pages = [re.sub(r"[0-9A-Za-z_-]{40,}", "", lea.get(PAGE.replace(GAME, i)).text) for i in (GAME, absent)]
    assert pages[0].replace(GAME, "ID") == pages[1].replace(absent, "ID")
    for said in ("Moss Garden", "Living room", "What this server has", "atlas.boreale.dev"):
        assert said not in pages[0]


# -- for an operator ------------------------------------------------------------------------------------------------


class Unit:
    """What `demand` reads of a console."""

    def __init__(self, titles: dict[str, Held] | None, *took: datetime, system: str | None = None) -> None:
        self.sheet = SimpleNamespace(model="Switch" if system else None, version=system)
        self.titles = titles
        self.taken = Took(took) if took or titles is None else None


class Took:
    def __init__(self, at: tuple[datetime, ...]) -> None:
        self.at = at

    def log(self, what: str, code: int | None = None) -> Log:
        return Log(self.at if what == GAME else (), (), datetime(2026, 1, 1, tzinfo=UTC))


def test_how_much_a_game_is_asked_for() -> None:
    now = datetime(2026, 12, 25, tzinfo=UTC)
    units: list[Any] = [
        Unit({GAME: Held(None, "1.0", True)}, now - timedelta(days=2)),
        Unit({GAME: Held(None, "1.2", False)}, now - timedelta(days=45)),
        Unit({OTHER: Held(None, "1.0", True)}),
        Unit(None),
    ]
    found = title_page.demand(units, GAME, now)
    assert (found.taken, found.sharing, found.have, found.late, found.listing) == (1, 3, 2, 1, 3)
    assert (found.older, found.telling) == (0, 0)
    told: list[Any] = [
        Unit({GAME: Held(None, "1.0", True)}, system="17.0.1"),  # behind: it would take the update
        Unit({GAME: Held(None, "1.2", False)}, system="17.0.1"),  # up to date: nothing to take
        Unit({OTHER: Held(None, "1.0", True)}, system="17.0.1"),  # it would take the game
        Unit(None, system="19.0.0"),
    ]
    found = title_page.demand(told, GAME, now, _offer(*FULL))
    assert (found.older, found.telling) == (2, 4)


def test_the_operator_reads_counts_and_no_name(tmp_path: Path) -> None:
    app = _library(tmp_path)
    boss = _operator(app)
    _pair(app, "lea", "Secret attic", ("library",))
    _sync(app, "lea", "Secret attic", (GAME, 0))
    lea = _signed(app)
    lea.get(PAGE)
    page = boss.get(SHEET).text
    assert "Every account" in page and "Secret attic" not in page
    body = page[page.index('<main id="content"') : page.index("</main>")]
    assert not re.search(r"\blea\b|\bzoe\b", body)
    app.state.accounts.update_user("zoe", rating_cap=RatingCap(age=7, unrated="hide"))
    page = boss.get(SHEET).text
    assert "1 of 2 accounts" in page and "Nobody gave its age rating" in page


def test_an_observer_reads_the_sheet_and_not_the_statistics(tmp_path: Path) -> None:
    app = _library(tmp_path)
    boss = _operator(app)
    assert "No console shares which games it has or downloads." in boss.get(SHEET).text
    _colleague(app, "ines", "observer", "correct horse battery staple")
    boss.cookies.clear()
    done = boss.post("/admin/login", data={"name": "ines", "password": "correct horse battery staple"})
    assert done.status_code == 303
    page = boss.get(SHEET)
    assert page.status_code == 200 and "Where it is" in page.text
    assert "No console shares" not in page.text and "Hash all again" not in page.text and "Hash again" not in page.text


def test_many_add_ons_are_folded(tmp_path: Path) -> None:
    app = _library(tmp_path)
    for n in range(20):
        (tmp_path / "games" / f"Moss Garden DLC [0100ABCD000212{n:02X}][v0].nsp").write_bytes(b"dlc" + bytes([n]))
    app.state.runtime.cycle(batch=50)
    page = _operator(app).get(SHEET).text
    assert "13 other files" in page and page.count('class="filerow"') == 23


def test_what_goes_on_for_a_game_now(tmp_path: Path) -> None:
    app = _library(tmp_path)
    title = app.state.runtime.browser.catalog().titles[GAME]
    sha256 = next(f.sha256 for f in title.files)
    rows = [SimpleNamespace(state=state, files=files) for state, files in (("waiting", (sha256,)), ("turn", (sha256,)))]
    asks = [
        SimpleNamespace(platform="switch", title_id=GAME, status="open"),
        SimpleNamespace(platform="switch", title_id=GAME, status="done"),
        SimpleNamespace(platform="switch", title_id=OTHER, status="open"),
    ]
    going = [SimpleNamespace(path=path, done=done) for path, done in ((GAME, False), (GAME, True), (OTHER, False))]
    runtime: Any = SimpleNamespace(
        line=SimpleNamespace(rows=lambda: [*rows, SimpleNamespace(state="waiting", files=("0" * 64,))]),
        asks=SimpleNamespace(requests=lambda: asks),
        traffic=SimpleNamespace(crossings=lambda: going),
    )
    assert title_page.ongoing(runtime, title, lambda path: (path, "base")) == title_page.Now(1, 1, 1)


def test_the_games_like_one_are_those_the_reader_may_see() -> None:
    shelf = {OTHER: "other", GAME: "this", UPDATE: "series"}
    assert title_page.alike([DLC[0], OTHER, GAME, UPDATE, OTHER], shelf, (GAME, UPDATE)) == ["other"]


def test_a_person_reads_what_atlas_says_of_a_game_and_finds_those_like_it(tmp_path: Path) -> None:
    app = _library(tmp_path)
    runtime = app.state.runtime
    (tmp_path / "games" / f"Pine Ferry [{OTHER}][v0].nsp").write_bytes(b"base")
    runtime.cycle(batch=50)
    copy = tmp_path / "atlas-demo.json"
    sides = {
        "atlas-demo": {GAME: {"name": "Moss Garden", "critics": [84, 27, "OpenCritic"], "themes": [["1", "Fantasy"]]}},
        "atlas-demo-similar": {GAME: [[OTHER, 90]]},
        "atlas-demo-popular": {GAME: [72, 45, 84]},
        "atlas-demo-also": {GAME: {"gog": ["moss"]}},
    }
    for name, games in sides.items():
        document = {"schema": 1, "games": games}
        (tmp_path / f"{name}.json").write_text(json.dumps({"schema": 1, "atlas": document}), "utf-8")
    runtime.atlas = runtime.projection.atlas = Atlas(copy)
    page = _signed(app).get(PAGE).text
    assert "84 / 100 (OpenCritic)" in page and "Fantasy" in page and "GOG" in page
    assert "Read 45% more this week" in page and "Games like it, here" in page and OTHER in page
    sheet = _operator(app).get(SHEET).text
    assert "27 reviews, OpenCritic" in sheet and "72 / 100" in sheet and "Games like it, here" in sheet


def test_a_console_on_an_older_system_is_told_what_asks_for_more() -> None:
    offer = _offer(*FULL)  # the game asks 9.0.0, its update 18.1.0, the DLC nothing
    assert [p.system for p in offer.parts] == ["9.0.0", "18.1.0", None]
    assert game.too_old(offer, "17.0.1") == ("update", "18.1.0")
    assert game.too_old(offer, "8.0.0") == ("update", "18.1.0")
    assert game.too_old(offer, "18.1.0") is None
    assert game.too_old(offer, "8.0.0", ("base",)) == ("base", "9.0.0")
    assert game.too_old(offer, "") is None
    names = ["Attic", "Bedroom", "Club", "Den", "Garage"]
    old = Sheet([], model="Switch", version="17.0.1", games=[], listed=True)
    bare = Sheet([], model="Switch", version="17.0.1")  # its system, not its games
    new = Sheet([], model="Switch 2", version="23.0.1", games=[], listed=True)
    other = Sheet([], model="PlayStation 5", version="9.0")
    on = game.consoles(
        GAME,
        offer,
        [_device(n) for n in names],
        [("d_Attic", old), ("d_Bedroom", new), ("d_Club", other), ("d_Den", bare), ("d_Garage", bare)],
        [_says("Den", (GAME, 131072)), _says("Garage", (GAME, 65536))],
        names={},
        platform=set(),
    )
    needs = {c.name: c.needs for c in on.rows}
    assert needs["Attic"] == ("update", "18.1.0")  # it has nothing of the game, and is told before it takes it
    assert "Bedroom" not in needs and "Club" not in needs
    assert needs["Den"] is None  # up to date: only the DLC is left, and they ask for nothing
    assert needs["Garage"] == ("update", "18.1.0") and on.without == 2  # Attic has it not, and is listed to be told
    removable = {c.name for c in on.rows if c.removable}
    assert removable == {"Attic", "Den", "Garage"}  # 17.0.1 runs the game (9.0.0), not its update (18.1.0)
    assert on.forced and on.removable


def test_the_page_says_a_console_is_too_old_for_the_game(tmp_path: Path) -> None:
    games = tmp_path / "games"
    games.mkdir()
    asked = (
        b"<ContentMeta><Type>Application</Type><Id>0x%s</Id><Version>0</Version>"
        b"<RequiredSystemVersion>%d</RequiredSystemVersion></ContentMeta>" % (GAME.lower().encode(), 22 << 26)
    )
    app = _bridge(tmp_path, sources=[FolderSource("games", games)], telemetry=TelemetryPlan(enabled=True))
    # over the plain file of the same name that the bridge of the tests is given
    (games / f"Moss Garden [{GAME}][v0].nsp").write_bytes(pfs0([("a.cnmt.xml", asked), ("x.nca", NCA)]))
    app.state.runtime.cycle(batch=50)
    token = _pair(app, "lea", "Bedroom", presets.PRESETS["full"])
    sent = _send(_console(app, token), system={"model": "switch", "version": "21.2.0"})
    assert sent.status_code == 201, sent.text
    page = _signed(app).get(PAGE).text
    assert "The game needs system 22.0.0 or later: this console is on 21.2.0." in page
    assert 'href="https://bivouac.boreale.dev/app/sphaira/" rel="noreferrer"' in page
    assert "app/goldleaf/" not in page  # the game itself asks for more: removing an update changes nothing
