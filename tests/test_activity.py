"""The activity page, the traffic it counts and the developer page."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lantern.uid import new_uid

from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource, load
from lantern_bridge.history import History
from lantern_bridge.traffic import Paired, Traffic
from test_admin import _admin, _client


def _dev(tmp_path: Path) -> TestClient:
    games = tmp_path / "games"
    games.mkdir(parents=True, exist_ok=True)
    config = Config(uid=new_uid(), name="Test shelf", developer=True, sources=[FolderSource("games", games)])
    return _admin(
        TestClient(make_app(config, tmp_path / "state", run=False), client=("127.0.0.1", 50000), follow_redirects=False)
    )


def _public(tmp_path: Path, host: str = "127.0.0.1") -> TestClient:
    """A bridge whose library answers without a token, so a test can make a request that counts."""
    games = tmp_path / "games"
    games.mkdir(parents=True, exist_ok=True)
    config = Config(uid=new_uid(), name="Test shelf", public=True, sources=[FolderSource("games", games)])
    return TestClient(make_app(config, tmp_path / "state", run=False), client=(host, 50000), follow_redirects=False)


def test_the_server_counts_what_it_answers_and_who_asked(tmp_path: Path) -> None:
    client = _admin(_public(tmp_path))
    traffic: Traffic = client.app.state.runtime.traffic  # type: ignore[attr-defined]
    assert traffic.totals.requests == 0  # the administration pages are not the library's traffic
    reply = client.get("/api/lantern/v1/apps", headers={"User-Agent": "TestSwitch/1.0"})
    assert reply.status_code == 200
    assert traffic.totals.requests == 1 and traffic.totals.sent >= len(reply.content)
    transfers, clients, recent = traffic.snapshot()
    assert not transfers  # nothing is left running
    assert [c.agent for c in clients] == ["TestSwitch/1.0"] and clients[0].requests == 1
    assert recent[0].path == "/api/lantern/v1/apps" and recent[0].status == 200
    assert traffic.rates()["requests"] > 0


def test_the_table_of_machines_does_not_grow_without_end() -> None:
    traffic = Traffic()
    for n in range(250):
        traffic.end(traffic.begin(f"10.0.{n // 250}.{n % 250}", "GET", "/x", None), "")
    assert len(traffic.clients) == 200 and traffic.totals.requests == 250


def test_a_big_fleet_stays_in_the_table_whatever_addresses_call(tmp_path: Path) -> None:
    history = History(tmp_path / "activity.sqlite3")
    traffic = Traffic(history=history, identify=lambda token: Paired(token, f"Switch {token}", "ana"))
    for n in range(500):
        traffic.end(traffic.begin("10.0.0.1", "GET", "/x", None, f"Bearer d{n}"), "")
    assert len(traffic._who) == 500  # nobody's token is looked up again for the next piece
    for n in range(300):
        traffic.end(traffic.begin(f"10.1.{n // 250}.{n % 250}", "GET", "/x", None), "")
    devices = [key for key in traffic.clients if key.startswith("device:")]
    assert len(devices) == 500 and len(traffic.clients) == 700
    traffic.close()
    history.close()
    again = Traffic(history=History(tmp_path / "activity.sqlite3"))
    assert len([key for key in again.clients if key.startswith("device:")]) == 500 and len(again.clients) == 700


def test_the_tokens_remembered_are_bounded_and_the_oldest_goes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lantern_bridge.traffic.TOKENS", 3)
    asked: list[str] = []

    def identify(token: str) -> Paired:
        asked.append(token)
        return Paired(token, token, "ana")

    traffic = Traffic(identify=identify)
    for token in ("a", "b", "c", "d", "d", "c", "a"):
        traffic.who("10.0.0.1", f"Bearer {token}")
    assert asked == ["a", "b", "c", "d", "a"]


def test_the_activity_page_and_its_live_block(tmp_path: Path) -> None:
    client = _admin(_public(tmp_path))
    client.get("/api/lantern/v1/apps", headers={"User-Agent": "TestSwitch/1.0"})
    page = client.get("/admin/activity")
    assert (
        page.status_code == 200
        and "Nothing is happening right now." in page.text  # one line, and no empty table
        and "Transfers in progress" not in page.text
        and 'data-live="/admin/activity?fragment=now"' in page.text
        and "Last request:" in page.text
    )
    fragment = client.get("/admin/activity?fragment=now")
    assert "<html" not in fragment.text and "Nothing is happening" in fragment.text and "Journal" not in fragment.text
    traffic = client.get("/admin/activity/traffic").text
    assert "TestSwitch/1.0" in traffic and 'data-live="/admin/activity/traffic?fragment=1"' in traffic
    assert "<html" not in client.get("/admin/activity/traffic?fragment=1").text
    client.post("/admin/lang", data={"lang": "fr", "next": "/admin/activity"})
    assert "Rien ne se passe en ce moment." in client.get("/admin/activity").text
    assert _client(tmp_path / "other").get("/admin/activity").status_code == 303  # needs the administrator


def test_the_developer_page_is_off_unless_asked(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    assert client.get("/admin/developer").status_code == 404
    assert client.post("/admin/developer/scan").status_code in (403, 404)
    assert "/admin/developer" not in client.get("/admin/").text


def test_the_developer_page_shows_requests_timings_and_raw_json(tmp_path: Path) -> None:
    client = _dev(tmp_path)
    games = tmp_path / "games"
    (games / "Aurora Quest [0100AAAA00000000][v0].nsp").write_bytes(b"base")
    client.app.state.runtime.cycle(batch=5)  # type: ignore[attr-defined]
    client.get("/.well-known/lantern")
    page = client.get("/admin/developer")
    assert page.status_code == 200 and "/.well-known/lantern" in page.text and "Aurora Quest" in page.text
    assert "/admin/developer" in client.get("/admin/").text
    raw = client.get("/admin/developer/title.json?id=0100aaaa00000000")
    body = raw.json()
    assert (
        raw.status_code == 200 and body["known"] and body["files"][0]["type"] == "base" and body["apps"][0]["title_id"]
    )
    assert client.get("/admin/developer/title.json?id=zz").json()["known"] is False
    token = page.text.split('name="csrf" value="')[1].split('"')[0]
    assert client.post("/admin/developer/forget", data={"csrf": token}, follow_redirects=False).status_code == 303
    assert client.post("/admin/developer/nonsense", data={"csrf": token}).status_code == 404


def test_the_developer_setting_is_saved_and_off_by_default(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    path = tmp_path / "state" / "config.toml"
    page = client.get("/admin/config/general")
    token = page.text.split('name="csrf" value="')[1].split('"')[0]
    assert "developer = false" in client.app.state.runtime.config.to_toml()  # type: ignore[attr-defined]
    done = client.post(
        "/admin/config/general",
        data={"csrf": token, "name": "Shelf", "remote_rate": "10", "developer": "on", "admin_lan_only": "on"},
    )
    assert done.status_code in (200, 303) and load(path).developer is True


def test_the_days_and_the_machines_survive_a_restart(tmp_path: Path) -> None:
    games = tmp_path / "games"
    games.mkdir()
    config = Config(uid=new_uid(), name="Test shelf", public=True, sources=[FolderSource("games", games)])
    app = make_app(config, tmp_path / "state", run=False)
    with TestClient(app, client=("10.0.0.7", 50000)) as client:
        client.get("/api/lantern/v1/apps", headers={"User-Agent": "TestSwitch/1.0"})
    again = make_app(config, tmp_path / "state", run=False).state.runtime
    assert [m.address for m in again.history.machines()] == ["10.0.0.7"]
    assert again.traffic.clients["addr:10.0.0.7"].requests == 1  # the table starts from what was kept
    today = again.history.days(3)[-1]
    assert today.requests == 1 and today.sent > 0
    assert again.traffic.totals.requests == 0  # "since the start" still means the start
    again.stop()


def test_a_paired_device_is_told_by_its_token_not_by_its_address(tmp_path: Path) -> None:
    games = tmp_path / "games"
    games.mkdir()
    config = Config(uid=new_uid(), name="Test shelf", sources=[FolderSource("games", games)])
    app = make_app(config, tmp_path / "state", run=False)
    traffic: Traffic = app.state.runtime.traffic
    traffic.identify = lambda token: Paired("dev1", "Switch of Ana · ana", "ana") if token == "good" else None
    assert traffic.who("10.0.0.7", "Bearer good") == ("device:dev1", "Switch of Ana · ana", "ana")
    assert traffic.who("10.0.0.7", "Bearer other") == ("addr:10.0.0.7", "", "")
    assert traffic.who("10.0.0.7", None) == ("addr:10.0.0.7", "", "")
    assert "good" not in repr(traffic._who)  # the token itself is never kept


def test_a_history_of_a_newer_version_is_left_alone(tmp_path: Path) -> None:
    import sqlite3

    from lantern_bridge.history import History

    path = tmp_path / "activity.sqlite3"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    history = History(path)
    assert not history.usable and history.days(2) == [] and history.machines() == []


def test_a_history_keeps_the_columns_and_tables_it_does_not_know(tmp_path: Path) -> None:
    import sqlite3

    from lantern_bridge.history import Delta, History

    path = tmp_path / "activity.sqlite3"
    first = History(path)
    first.event("scan", "games", "+1")
    first.add([Delta("addr:10.0.0.2", "", "10.0.0.2", "agent", 1.0, 2.0, 1, 5, 0)])
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE events ADD COLUMN later TEXT DEFAULT 'kept'")
    db.execute("CREATE TABLE later_table (x)")
    db.execute("INSERT INTO later_table VALUES (1)")
    db.commit()
    db.close()
    again = History(path)  # opens, prunes and writes again
    again.event("scan", "games", "+2")
    assert again.usable and [e.detail for e in again.events(10)] == ["+2", "+1"]
    db = sqlite3.connect(path)
    assert db.execute("SELECT later FROM events ORDER BY ts LIMIT 1").fetchone() == ("kept",)
    assert db.execute("SELECT x FROM later_table").fetchall() == [(1,)]
    db.close()


def test_the_scans_say_what_they_found(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    games = tmp_path / "games"
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    (games / "Aurora Quest [0100AAAA00000000][v0].nsp").write_bytes(b"base")
    (games / "Night [0100BBBB00000000][v0].nsp").write_bytes(b"night")
    runtime.cycle(batch=5)
    (games / "Night [0100BBBB00000000][v0].nsp").unlink()
    (games / "Aurora Quest [0100AAAA00000000][v0].nsp").write_bytes(b"base, changed")
    runtime.cycle(batch=5)
    seen = [(kind, path) for _, _, kind, path in runtime.stats.changes]
    assert set(seen[:2]) == {
        ("changed", "Aurora Quest [0100AAAA00000000][v0].nsp"),
        ("removed", "Night [0100BBBB00000000][v0].nsp"),
    }  # the newest scan comes first
    assert ("added", "Night [0100BBBB00000000][v0].nsp") in seen
    page = client.get("/admin/activity")
    # the line of a scan opens on the names of its files, which the journal itself does not keep
    line = page.text.split('class="ev scan"', 1)[1].split("</li>\n", 1)[0]
    assert "1 file changed, 1 file removed" in line and "Aurora Quest" in line and line.count("<code>") == 2
    assert all("Aurora" not in e.detail for e in runtime.history.events())
    runtime.stats.changes.clear()  # the bridge started again
    assert "<details" not in client.get("/admin/activity?fragment=journal").text


def test_the_check_of_a_title_tells_what_a_console_would_meet(tmp_path: Path) -> None:
    from lantern_bridge import selfcheck

    client = _dev(tmp_path)
    games = tmp_path / "games"
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    assert [s.status for s in selfcheck.check(runtime, "0100AAAA00000000")] == [selfcheck.FAIL]  # unknown
    (games / "Aurora Quest [0100AAAA00000000][v0].nsp").write_bytes(b"base" * 40000)
    runtime.cycle(batch=5)
    runtime.browser.forget()  # the catalogue is cached for a few seconds
    steps = selfcheck.check(runtime, "0100AAAA00000000")
    assert all(s.status == selfcheck.OK for s in steps) and len(steps) == 4  # index, sheet, provenance, the app
    page = client.get("/admin/developer/check?id=0100AAAA00000000")
    assert page.status_code == 200 and "readable at both ends" in page.text
    (games / "Aurora Quest [0100AAAA00000000][v0].nsp").write_bytes(b"short")  # changed under the index's feet
    broken = selfcheck.check(runtime, "0100AAAA00000000")
    assert any(s.status == selfcheck.FAIL and "scan again" in s.detail for s in broken)
    (games / "Aurora Quest [0100AAAA00000000][v0].nsp").unlink()
    assert any("cannot be read" in s.detail for s in selfcheck.check(runtime, "0100AAAA00000000"))
    assert client.get("/admin/developer/check?id=nonsense").status_code == 404


def test_a_health_check_and_a_browser_are_noise_not_traffic(tmp_path: Path) -> None:
    client = _admin(_public(tmp_path))
    traffic: Traffic = client.app.state.runtime.traffic  # type: ignore[attr-defined]
    client.get("/.well-known/lantern", headers={"User-Agent": "Python-urllib/3.13"})  # the container's health check
    client.get("/", headers={"accept": "text/html", "User-Agent": "Firefox"})
    client.get("/favicon.ico")
    assert traffic.totals.requests == 0 and traffic.totals.simple == 3
    transfers, clients, recent = traffic.snapshot()
    assert not clients and not transfers and traffic.rates()["requests"] == 0  # no "machine" for a health check
    assert [r.simple for r in recent] == [True, True, True]
    client.get("/api/lantern/v1/apps")
    assert traffic.totals.requests == 1 and traffic.totals.simple == 3


def test_a_token_makes_any_request_the_librarys(tmp_path: Path) -> None:
    traffic = Traffic()
    assert Traffic.simple("/", None) and Traffic.simple("/.well-known/lantern", None)
    assert not Traffic.simple("/", "Bearer abc") and not Traffic.simple("/api/lantern/v1/apps", None)
    traffic.note_simple("10.0.0.2", "GET", "/", 200, "")
    assert traffic.totals.requests == 0 and traffic.totals.simple == 1


def test_the_activity_page_and_the_metrics_say_how_many_are_apart(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    client.get("/.well-known/lantern")
    assert "1 simple request, apart" in client.get("/admin/activity/traffic").text
    client.post("/admin/lang", data={"lang": "fr", "next": "/admin/activity"})
    assert "1 requête simple, à part" in client.get("/admin/activity/traffic").text


def test_a_transfer_in_progress_shows_its_share_and_the_page_draws_the_rates(tmp_path: Path) -> None:
    client = _admin(_public(tmp_path))
    traffic: Traffic = client.app.state.runtime.traffic  # type: ignore[attr-defined]
    transfer = traffic.begin("10.0.0.7", "GET", "/api/lantern/v1/files/x", None)
    transfer.total = 1000
    traffic.sent(transfer, 250)
    page = client.get("/admin/activity?fragment=now").text
    assert 'max="1000" value="250"' in page  # its share of the announced length
    assert 'data-spark="0"' in page and 'data-spark="1"' in page and "data-sample=" in page
    transfer.total = 0  # no length announced: no bar, and nothing divides by zero
    assert 'max="0"' not in client.get("/admin/activity?fragment=now").text
    traffic.end(transfer, "")


def test_the_command_box_finds_titles_by_name_and_only_for_a_signed_in_session(tmp_path: Path) -> None:
    client = _dev(tmp_path)  # signed in already
    assert client.get("/admin/library/find?q=zzzz").json() == []
    assert client.get("/admin/library/find?q=").status_code == 200
    anonymous = TestClient(client.app, client=("127.0.0.1", 50001), follow_redirects=False)
    assert anonymous.get("/admin/library/find?q=a").status_code == 401


def test_the_bridge_keeps_the_last_day_and_the_last_minute_of_its_traffic() -> None:
    traffic = Traffic()
    assert len(traffic.day()) >= 144 and all(r == 0 and b == 0 for _, r, b in traffic.day())  # no holes, no traffic
    transfer = traffic.begin("10.0.0.9", "GET", "/api/lantern/v1/apps", None)
    traffic.sent(transfer, 4096)
    traffic.end(transfer, "")
    day = traffic.day()
    assert sum(r for _, r, _ in day) == 1 and sum(b for _, _, b in day) == 4096
    assert [s for s, *_ in day] == sorted(s for s, *_ in day)  # oldest first
    seconds = traffic.seconds(30)
    assert len(seconds) == 30 and sum(b for _, _, b in seconds) == 4096 and sum(r for _, r, _ in seconds) == 1


def test_the_last_day_is_cut_to_a_day() -> None:
    traffic = Traffic()
    long_ago = int(time.time() // 60) - 3 * 24 * 60
    traffic._minutes[long_ago] = [5, 5]
    traffic._minutes.update({long_ago + i: [1, 1] for i in range(1, 1500)})
    traffic.end(traffic.begin("10.0.0.9", "GET", "/x", None), "")  # a write cuts what is older than a day
    assert min(traffic._minutes) > int(time.time() // 60) - 24 * 60


def test_the_activity_page_draws_the_last_day_and_seeds_the_curve(tmp_path: Path) -> None:
    client = _admin(_public(tmp_path))
    client.get("/api/lantern/v1/apps", headers={"User-Agent": "TestSwitch/1.0"})
    page = client.get("/admin/activity/traffic").text
    assert 'class="card daychart"' in page and "<rect" in page and "data-seed=" in page


def test_a_transfer_is_read_by_the_name_of_its_title_and_of_its_console(tmp_path: Path) -> None:
    client = _dev(tmp_path)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    (tmp_path / "games" / "Aurora Quest [0100AAAA00000000][v0].nsp").write_bytes(b"base")
    runtime.cycle(batch=5)
    runtime.browser.forget()
    address = runtime.projection.library.apps()[0].file.rpartition("/")[2]
    transfer = runtime.traffic.begin("10.0.0.7", "GET", f"/api/lantern/v1/files/{address}", None)
    transfer.label = "Living room"
    page = client.get("/admin/activity").text
    assert "Aurora Quest" in page and address not in page and "Living room" in page
    assert "Nothing is happening right now." not in page
    transfer.path = "/api/lantern/v1/files/unknown"
    assert "files/unknown" in client.get("/admin/activity").text  # an address that says nothing is shown as it is
