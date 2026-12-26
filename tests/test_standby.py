# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A bridge leaves its sealed copies with another one, which goes on in its place, and gives the place back."""

from __future__ import annotations

import base64
import contextlib
import gc
import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from lantern_bridge import age, complete, deposits, nearby, sealing, standby, standin, twins
from lantern_bridge.app import make_app
from lantern_bridge.config import BackupPlan, Config, LanternSource, RommSource, load, save
from lantern_bridge.deposits import Deposit, Deposits
from lantern_bridge.sources.lantern import LEFT, LanternShop
from lantern_bridge.standby import LEAVING, SUPERSEDED, Standby
from lantern_bridge.standin import StandIn, StandIns
from neighbourhood import Bridge, Net, net, sha  # noqa: F401  (a fixture)
from test_account_pages import _console, _pair
from test_age import KEY
from test_app_backups import _ids, _seal, _send
from test_complete import FULL, PUBLIC

BROWSER = {"accept": "text/html"}


def shut(app: Any) -> None:
    """As when its process ends: Windows moves no file that is still open."""
    state = app.state.runtime.state_dir
    app.state.runtime.close()
    app.state.accounts.close()
    for one in gc.get_objects():
        if isinstance(one, sqlite3.Connection):
            with contextlib.suppress(sqlite3.ProgrammingError):  # closed already
                if Path(one.execute("PRAGMA database_list").fetchone()[2]).parent.resolve() == state.resolve():
                    one.close()


class Duo:
    """`home`, which leaves its copies at `attic`."""

    def __init__(self, net: Net, folder: Path, monkeypatch: pytest.MonkeyPatch, copies: str = "light") -> None:  # noqa: F811
        self.net, self.monkeypatch = net, monkeypatch
        self.attic = Bridge(net, folder, "attic")
        self.home = Bridge(net, folder, "home", reads=("attic",), backup=BackupPlan(True, key=PUBLIC))
        self.home.join(self.attic, "home")
        config = self.home.runtime.config
        at = next(n for n, s in enumerate(config.sources) if s.id == "attic")
        source = config.sources[at]
        assert isinstance(source, LanternSource)
        config.sources[at] = replace(source, copies=copies)
        self.state = folder / "home" / "state"
        save(self.state / "config.toml", config)
        self.standby.configure(self.home.runtime)
        self.attic.app.state.standins.look = lambda: None  # no process here
        monkeypatch.setattr(twins, "look", lambda *_a, **_k: None)

    @property
    def standby(self) -> Standby:
        found: Standby = self.home.app.state.standby
        return found

    @property
    def deposits(self) -> Deposits:
        found: Deposits = self.attic.app.state.deposits
        return found

    @property
    def standins(self) -> StandIns:
        found: StandIns = self.attic.app.state.standins
        return found

    @property
    def deposit(self) -> Deposit:
        return self.deposits.all()[0]

    @staticmethod
    def turn(of: Standby) -> None:
        for one in of.places.values():
            one.due = float("-inf")
        of.turn()

    def accept(self) -> None:
        self.turn(self.standby)
        assert self.deposits.set(self.deposit.device, "on") is not None
        self.turn(self.standby)

    def start(self, state: Path) -> Any:
        """A bridge started on a state, in the place of the one that answers as `home`."""
        app = make_app(load(state / "config.toml"), state, run=False)
        self.net.hosts["home"] = TestClient(app, base_url="https://home")
        app.state.standby.first()
        return app

    def fall(self) -> None:
        """The machine of `home` dies, some time ago."""
        self.net.off.add("home")
        self.deposit.heard = float("-inf")

    def take(self, **how: Any) -> StandIn:
        return self.standins.take(self.deposit.device, KEY, 8199, **how)

    def stand_in(self) -> Any:
        """The bridge that goes on at the attic, in this process."""
        self.take()
        self.net.off.discard("home")
        return self.start(self.standins.state_of(self.standins.all()[0]))


def _closed(of: Standby) -> dict[str, Any]:
    assert of.closed is not None
    return of.closed


def _ready(of: Standby) -> standby.Ready | None:
    return of.ready


@pytest.fixture
def duo(net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Duo:  # noqa: F811
    return Duo(net, tmp_path, monkeypatch)


# -- leaving copies ------------------------------------------------------------------------------------------------


def test_nothing_is_left_before_somebody_accepts(duo: Duo) -> None:
    duo.turn(duo.standby)
    assert (duo.deposit.state, duo.deposit.name, duo.deposit.account) == ("waiting", "Bridge home", "home")
    assert duo.standby.places["attic"].state == "waiting" and duo.deposits.left(duo.deposit) == []
    assert not (duo.deposits.path).exists()
    duo.accept()
    assert [c.kind for c in duo.deposits.left(duo.deposit)] == ["copy"]
    assert json.loads(duo.deposits.path.read_text())["deposits"][0]["state"] == "on"


def test_the_copy_opens_with_the_key_of_the_operator_alone(duo: Duo) -> None:
    duo.home.accounts.create_user("lea", ["library"])
    duo.accept()
    path = duo.deposits.copies(duo.deposit)[0].path
    copy, config = complete.settings_in(path, KEY)
    assert copy.uid == duo.home.runtime.config.uid == config.uid and copy.holds["accounts"] == 1 and not copy.whole
    with pytest.raises(complete.OtherKey):
        complete.settings_in(path, age.new_key())
    assert not (duo.state / "standby").exists() or not list((duo.state / "standby").iterdir())


def test_a_copy_leaves_when_something_changed_and_once_a_day(duo: Duo, monkeypatch: pytest.MonkeyPatch) -> None:
    duo.accept()
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 1000)
    duo.turn(duo.standby)
    assert len(duo.deposits.copies(duo.deposit)) == 1  # nothing changed
    (duo.state / "news.json").write_text("{}")
    duo.turn(duo.standby)
    assert len(duo.deposits.copies(duo.deposit)) == 2
    (duo.state / "news.json").write_text('{"schema": 1}')
    duo.turn(duo.standby)
    assert len(duo.deposits.copies(duo.deposit)) == 2  # too soon after the last one
    monkeypatch.setattr(time, "time", lambda: now + 90_000)
    duo.turn(duo.standby)
    assert len(duo.deposits.copies(duo.deposit)) == 3


def test_who_may_come_in_leaves_alone_within_a_minute(duo: Duo) -> None:
    duo.accept()
    duo.home.accounts.create_user("lea", ["library"])
    duo.turn(duo.standby)
    duo.turn(duo.standby)
    kinds = [c.kind for c in duo.deposits.left(duo.deposit)]
    assert sorted(kinds) == ["access", "copy"]
    duo.home.accounts.delete_user("lea")
    duo.turn(duo.standby)
    assert sorted(c.kind for c in duo.deposits.left(duo.deposit)) == ["access", "copy"]  # the newest alone


def test_without_a_recovery_key_nothing_leaves_and_the_page_can_say_why(duo: Duo) -> None:
    duo.home.runtime.config.backup.key = None
    duo.accept()
    assert duo.standby.places["attic"].error == standby.NO_KEY and duo.deposits.left(duo.deposit) == []


def test_a_large_copy_goes_by_pieces_and_goes_on_where_it_stopped(duo: Duo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(standby, "PIECE", 1000)
    sent: list[int] = []
    usual = LanternShop.leave

    def breaking(self: LanternShop, sha256: str, piece: bytes, **said: Any) -> Any:
        sent.append(said["offset"])
        if len(sent) == 3:  # the piece arrives, and its answer is lost
            usual(self, sha256, piece, **said)
            return usual(self, sha256, piece, **said)
        return usual(self, sha256, piece, **said)

    monkeypatch.setattr(LanternShop, "leave", breaking)
    duo.accept()
    left = duo.deposits.copies(duo.deposit)[0]
    assert left.size > 4000 and sent[:4] == [0, 1000, 2000, 3000]
    assert complete.check(left.path, duo.state, KEY).copy.kind == complete.COMPLETE
    assert not list(left.path.parent.glob(".*"))


def test_the_disk_of_the_other_one_has_the_last_word(duo: Duo) -> None:
    duo.deposits.floor = 1 << 62
    duo.accept()
    assert duo.standby.places["attic"].error == standby.FULL and duo.deposits.left(duo.deposit) == []


def test_a_server_that_keeps_no_copy_says_so(duo: Duo) -> None:
    duo.net.instead = lambda r: httpx.Response(404) if r.url.path == LEFT else None
    duo.turn(duo.standby)
    assert "keeps copies" in duo.standby.places["attic"].error


# -- what is kept, and for whom ------------------------------------------------------------------------------------


def _put(store: Deposits, one: Deposit, at: float, data: bytes, **how: Any) -> Any:
    from neighbourhood import sha

    data = age.INTRO + data
    return store.take(one, sha(data), 0, data, kind=how.pop("kind", "copy"), size=len(data), at=at, **how)


def test_the_last_copies_stay_and_one_a_day_before(tmp_path: Path) -> None:
    store, one = Deposits(tmp_path), Deposit("d1", state="on")
    store.floor = 0
    day, now = 86400, 20_000 * 86400 + 4000
    for n in range(6 * 24):  # one an hour for six days
        assert _put(store, one, now - (6 * 24 - n) * 3600, str(n).encode())["done"]
    times = [c.at for c in store.copies(one)]
    assert len(times) == deposits.NEWEST + deposits.DAYS and times[0] == now - 3600
    assert len({int(t // day) for t in times[2:]}) >= deposits.DAYS


def test_what_is_not_whole_or_not_sealed_is_not_kept(tmp_path: Path) -> None:
    from neighbourhood import sha

    store, one = Deposits(tmp_path), Deposit("d1", state="on")
    store.floor = 0
    assert store.take(one, sha(b"plain"), 0, b"plain", kind="copy", size=5, at=1)["why"] == "damaged"
    data = age.INTRO + b"x"
    assert store.take(one, "0" * 64, 0, data, kind="copy", size=len(data), at=1)["why"] == "damaged"
    assert store.take(one, sha(data), 0, data + b"more", kind="copy", size=len(data), at=1)["why"] == "damaged"
    assert store.take(one, sha(data), 9, data, kind="copy", size=len(data), at=1) == {"have": 0, "done": False}
    assert store.left(one) == [] and not list((tmp_path / "deposits" / "d1").iterdir())


def test_only_the_device_that_left_a_copy_reads_it(duo: Duo, tmp_path: Path) -> None:
    duo.accept()
    sha256 = duo.deposits.copies(duo.deposit)[0].sha256
    other = Bridge(duo.net, tmp_path, "other", reads=("attic",))
    other.join(duo.attic, "somebody")
    with pytest.raises(Exception, match=r"."):
        other.shop("attic").take_back(sha256, 0)
    assert duo.home.shop("attic").take_back(sha256, 0).startswith(age.INTRO)
    assert duo.attic.client.get(f"{LEFT}/{sha256}").status_code == 401
    assert duo.deposits.set(duo.deposit.device, "refused") is not None
    assert not (duo.deposits.folder / duo.deposit.device).exists()


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"schema": 2, "uid": "u", "machine": "s", "number": 0},
        {"schema": 1, "uid": "u", "machine": "s", "number": -1},
        {"schema": 1, "uid": "u", "machine": "s", "number": True},
        {"schema": 1, "uid": "", "machine": "s", "number": 0},
        [],
    ],
)
def test_a_word_that_is_not_understood_is_refused(document: Any) -> None:
    assert deposits.read_said(document) is None


def test_a_file_of_a_newer_version_is_left_as_it_is(tmp_path: Path) -> None:
    for name, make in (
        ("deposits.json", Deposits),
        ("standby.json", lambda state: Standby(state, state / "config.toml")),
    ):
        (tmp_path / name).write_text('{"schema": 99, "new": 1}')
        assert make(tmp_path).locked is not None
        assert (tmp_path / name).read_text() == '{"schema": 99, "new": 1}'
    (tmp_path / "stand-ins").mkdir()
    (tmp_path / "stand-ins" / "list.json").write_text('{"schema": 99}')
    assert StandIns(tmp_path, Deposits(tmp_path / "other")).locked is not None


def test_what_a_newer_version_added_stays(tmp_path: Path) -> None:
    row = {"device": "d1", "uid": "u", "state": "on", "later": 1}
    (tmp_path / "deposits.json").write_text(json.dumps({"schema": 1, "more": 2, "deposits": [row]}))
    store = Deposits(tmp_path)
    store.claim("d1", 3, "me")
    said = json.loads((tmp_path / "deposits.json").read_text())
    assert said["more"] == 2 and said["deposits"][0]["later"] == 1 and said["deposits"][0]["number"] == 3


# -- taking the place ----------------------------------------------------------------------------------------------


def test_it_takes_the_right_key_and_a_bridge_that_is_down(duo: Duo, monkeypatch: pytest.MonkeyPatch) -> None:
    device = "nobody"
    with pytest.raises(standin.Refused, match="no copy"):
        duo.standins.take(device, KEY, 8199)
    duo.accept()
    device = duo.deposit.device
    with pytest.raises(standin.Refused, match="still answers"):
        duo.take()
    duo.fall()
    with pytest.raises(standin.Refused, match="does not open"):
        duo.standins.take(device, age.new_key(), 8199)
    with pytest.raises(standin.Refused, match="port"):
        duo.standins.take(device, KEY, 0)
    monkeypatch.setattr(twins, "look", lambda *_a, **_k: twins.Twin("https://home", "x", 0))
    with pytest.raises(standin.Refused, match="still answers"):
        duo.take()
    assert duo.take(insist=True).number == 1
    with pytest.raises(standin.Refused, match="already"):
        duo.take()


def test_the_consoles_go_on_there_and_the_key_is_written_nowhere(duo: Duo) -> None:
    duo.home.accounts.create_user("lea", ["library"])
    duo.home.accounts.add_token("her-token", "lea", "Handheld", ["library"])
    duo.accept()
    duo.home.accounts.create_user("late", ["library"])  # after the copy: the accesses alone
    duo.turn(duo.standby)
    duo.fall()
    app = duo.stand_in()
    assert app.state.runtime.config.uid == duo.home.runtime.config.uid
    said = duo.net.hosts["home"].get("/api/lantern/v1/account", headers={"Authorization": "Bearer her-token"})
    assert said.json()["name"] == "lea" and app.state.accounts.user("late") is not None
    assert app.state.standby.record.restorations == 1 and app.state.standby.closed is None
    secret = KEY.encode()
    for path in (duo.attic.folder / "state").rglob("*"):
        assert not path.is_file() or secret not in path.read_bytes(), path
    duo.turn(app.state.standby)  # it leaves its own copies there in turn
    assert len(duo.deposits.copies(duo.deposit)) == 2 and duo.deposit.holder == app.state.standby.me


def test_the_seal_key_of_the_host_is_not_touched(duo: Duo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    duo.accept()
    duo.fall()
    mine = tmp_path / "mine.key"
    mine.write_text("mine")
    monkeypatch.setenv("LANTERN_BRIDGE_SEAL_KEY", str(mine))
    one = duo.take()
    assert mine.read_text() == "mine" and (duo.standins.state_of(one) / "seal.key").exists()


# -- when the old one comes back -----------------------------------------------------------------------------------


def _returns(duo: Duo) -> tuple[Any, Any]:
    """The stand-in, and the old bridge that starts again beside it. Both speak with the attic."""
    duo.fall()
    there = duo.stand_in()
    there_client = duo.net.hosts["home"]
    old = duo.start(duo.state)
    duo.net.hosts["home"] = there_client
    return there, old


def test_the_old_one_closes_before_it_serves_anybody(duo: Duo) -> None:
    duo.accept()
    shut(duo.home.app)
    _, old = _returns(duo)
    closed = old.state.standby.closed
    assert closed is not None and (closed["why"], closed["number"]) == (SUPERSEDED, 1)
    client = TestClient(old, base_url="https://home", follow_redirects=False)
    refused = client.get("/api/lantern/v1/account")
    assert refused.status_code == 503 and refused.headers["retry-after"] and refused.json()["schema"]
    page = client.get("/", headers=BROWSER)
    assert page.status_code == 503 and "Another one took its place" in page.text
    assert client.get("/admin/library").headers["location"] == "/admin/standby"
    assert client.get("/healthz").json() == {"schema": 1, "status": "warn"}
    assert client.get("/.well-known/lantern-bridge").json()["closed"] is True
    # and it is no twin to worry about
    asked = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=client.get(r.url.path).content))
    )
    assert twins.ask("https://home", old.state.runtime.config.uid, asked) is None


def test_the_same_number_on_another_machine_is_closed_too(duo: Duo, tmp_path: Path) -> None:
    duo.accept()
    path = duo.deposits.copies(duo.deposit)[0].path
    apps = []
    for name in ("one", "two"):
        state = tmp_path / name
        state.mkdir()
        complete.restore(path, state, state / "config.toml", KEY)
        apps.append(duo.start(state))
    assert apps[0].state.standby.closed is None and apps[1].state.standby.closed is not None


def test_one_that_reaches_nobody_opens(duo: Duo) -> None:
    duo.accept()
    shut(duo.home.app)
    duo.fall()
    duo.stand_in()
    duo.net.off.add("attic")
    assert duo.start(duo.state).state.standby.closed is None


def test_the_old_one_takes_its_place_back_with_the_last_copy(duo: Duo) -> None:
    duo.home.accounts.create_user("lea", FULL)
    lea = _console(duo.home.app, _pair(duo.home.app, "lea", "Living room", FULL))
    assert _send(lea, _seal()).status_code == 201
    held = _ids(lea)
    duo.accept()
    time.sleep(1.1)  # the times of what follows are in seconds: it comes after the copy
    # what the stand-in never knows
    duo.home.accounts.create_user("stray", ["library"])
    duo.home.accounts.add_token("stray-token", "stray", "Tablet", ["library"])
    assert _send(lea, _seal()).status_code == 201
    shut(duo.home.app)
    there, old = _returns(duo)
    there.state.accounts.create_user("new-one", ["library"])
    mine, its = old.state.standby, there.state.standby
    assert mine.come_back(age.new_key()) == standby.WRONG_KEY and mine.come_back("no key") == standby.WRONG_KEY
    assert mine.come_back(KEY) is None
    duo.turn(mine)
    assert _ready(mine) is None and duo.deposit.coming  # it waits for the last copy
    duo.turn(its)
    assert _closed(its)["why"] == LEAVING
    its.wake()
    its.first()  # it starts again, closed: no copy is made while it does, and none is said to be
    assert {duo.deposit.last, _closed(its).get("left")} == {"", None}
    duo.turn(its)
    assert _closed(its)["left"] is True and duo.deposit.last
    duo.turn(mine)
    assert mine.ready is not None and mine.ready.number == 2
    shut(old)
    assert mine.settle() and not (duo.state / "standby").exists()
    back = duo.start(duo.state)
    again = back.state.standby
    assert again.closed is None and again.record.restorations == 2
    assert {u.name for u in back.state.accounts.users()} == {"lea", "new-one"}
    duo.turn(its)
    assert its.closed["why"] == SUPERSEDED and duo.standins.all()[0].state == "back"
    # the backup made before the light copy came back by itself; the rest is listed, and taken one by one
    found = {(s["kind"], s["name"]) for s in again.strays}
    assert ("account", "stray") in found and len(again.strays) == 2
    backup = next(s for s in again.strays if s["kind"] == "backup")
    assert backup["id"] not in held
    assert again.take_stray("account:stray") and again.take_stray(backup["id"]) and not again.take_stray("nothing")
    assert back.state.accounts.device_of("stray-token").user == "stray" and again.strays == []
    token = lea.headers["authorization"].removeprefix("Bearer ")
    assert len(_ids(_console(back, token))) == 2


def test_without_a_last_copy_the_latest_will_do(duo: Duo) -> None:
    duo.accept()
    shut(duo.home.app)
    _, old = _returns(duo)
    mine = old.state.standby
    assert mine.come_back(KEY) is None
    duo.turn(mine)
    assert mine.ready is None
    mine.take_latest()
    duo.turn(mine)
    assert mine.ready is not None


@pytest.mark.parametrize("kind", ["copy", "access"])
def test_a_copy_the_bridge_did_not_make_does_not_come_back(duo: Duo, tmp_path: Path, kind: str) -> None:
    """Who keeps the copies knows the public key they are sealed for, and could seal one of its own."""
    duo.accept()
    shut(duo.home.app)
    _, old = _returns(duo)
    config = load(duo.state / "config.toml")
    theirs = tmp_path / "theirs"
    made = make_app(config, theirs, run=False)
    made.state.accounts.create_user("intruder", ["library", "admin"])
    shut(made)
    (theirs / sealing.FILE).write_bytes(base64.b64encode(b"k" * 32))
    save(theirs / "config.toml", config)
    folder, at = duo.deposits.folder / duo.deposit.device, int(time.time()) + 60
    if kind == "copy":
        complete.make(theirs, theirs / "config.toml", folder / "made", PUBLIC, now=at)
    else:
        complete.write_access(theirs, theirs / "config.toml", folder, PUBLIC, now=at)
        (folder / complete.ACCESS).rename(folder / "made")
    (folder / "made").rename(folder / f"{kind}-{at}-{sha((folder / 'made').read_bytes())}.age")
    mine = old.state.standby
    assert mine.come_back(KEY) is None
    mine.take_latest()
    duo.turn(mine)
    assert (mine.ready, mine.failed) == (None, standby.OTHER_BRIDGE)
    assert mine.closed is not None


def test_one_that_gives_up_lets_the_other_open_again(duo: Duo) -> None:
    duo.accept()
    shut(duo.home.app)
    there, old = _returns(duo)
    mine, its = old.state.standby, there.state.standby
    mine.come_back(KEY)
    duo.turn(mine)
    duo.turn(its)
    assert its.closed is not None
    mine.give_up()
    duo.turn(mine)
    duo.turn(its)
    assert its.closed is None and mine.closed is not None


def test_one_that_waits_too_long_opens_by_itself(duo: Duo, monkeypatch: pytest.MonkeyPatch) -> None:
    duo.standby._shut(LEAVING, source="attic", heard=time.time() - standby.HANDING - 1)
    duo.net.off.add("attic")
    duo.turn(duo.standby)
    assert duo.standby.closed is None


def test_the_old_one_may_go_on_as_it_is(duo: Duo) -> None:
    duo.accept()
    shut(duo.home.app)
    there, old = _returns(duo)
    old.state.standby.open_anyway()
    assert old.state.standby.closed is None and old.state.standby.record.restorations == 2
    duo.turn(old.state.standby)
    duo.turn(there.state.standby)
    assert there.state.standby.closed["why"] == SUPERSEDED and duo.standins.all()[0].state == "back"


def test_its_own_address_closes_it_only_when_the_certificate_proves_itself(
    duo: Duo, monkeypatch: pytest.MonkeyPatch
) -> None:
    duo.home.runtime.config.mail.site = "https://home.example.org"
    asked: list[Any] = []

    def ask(address: str, uid: str, client: httpx.Client) -> twins.Twin:
        asked.append((address, client))
        return twins.Twin(address, "other", 4)

    monkeypatch.setattr(twins, "ask", ask)
    usual, made = httpx.Client, []

    def watched(**how: Any) -> httpx.Client:
        made.append(how)
        return usual(**how)

    monkeypatch.setattr(httpx, "Client", watched)
    duo.turn(duo.standby)
    assert made[0].get("verify", True) is True and asked[0][0] == "https://home.example.org"
    closed = duo.standby.closed
    assert closed is not None and closed["number"] == 4 and duo.standby.come_back(KEY) == standby.GONE


# -- the one that stands in, for real ------------------------------------------------------------------------------


def _until(true: Callable[[], object], seconds: float = 40) -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end
        time.sleep(0.1)


def test_a_process_of_its_own_runs_and_ends_with_its_host(duo: Duo) -> None:
    duo.accept()
    duo.fall()
    del duo.standins.look  # the real one
    port = standin.PORT
    port = next(p for p in range(18090, 18200) if standin.free(None, p))
    one = duo.standins.take(duo.deposit.device, KEY, port)
    process = one.process
    assert process is not None

    def looked(at: StandIn) -> StandIn:
        duo.standins.look()
        return at

    _until(lambda: looked(one).ready)
    process.kill()
    process.wait(10)
    _until(lambda: looked(one).failures == 1 and one.process is None)
    one.due = float("-inf")
    _until(lambda: looked(one).ready)
    process = one.process
    assert process is not None
    duo.standins.close()
    assert process.poll() == 0 and one.process is None
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"http://127.0.0.1:{port}/healthz", trust_env=False)


def test_a_stand_in_speaks_to_its_host_at_home(monkeypatch: pytest.MonkeyPatch) -> None:
    host = nearby.Host("Attic", "http://127.0.0.1:8080", nearby.WORD, ("https://attic.example.org",), ("192.0.2.1",))
    assert nearby.read(host.dump()) == host and nearby.read(None) is None and nearby.read('{"schema": 2}') is None
    monkeypatch.setattr(nearby, "HOST", host)
    assert nearby.client("https://elsewhere.example.org/", 5) is None
    client = nearby.client("https://attic.example.org/", 5)
    assert client is not None
    seen: list[httpx.Request] = []

    def took(_self: object, request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", took)
    client.get("https://attic.example.org/api?x=1")
    assert str(seen[0].url) == "http://127.0.0.1:8080/api?x=1" and seen[0].headers["host"] == "attic.example.org"
    assert nearby.known(seen[0].headers[nearby.HEADER]) and not nearby.known("another") and not nearby.known(None)


def test_the_secrets_a_stand_in_misses_are_named() -> None:
    config = Config(uid="x", sources=[RommSource("romm", "https://romm.example.org", token_env="ROMM_TOKEN")])
    assert standin.secrets_named(config) == ["ROMM_TOKEN"]
