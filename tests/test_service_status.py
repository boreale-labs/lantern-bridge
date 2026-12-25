# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The status page: what each service says, who may read it, what it never tells, and what it remembers."""

from __future__ import annotations

import ast
import itertools
import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from lantern.uid import new_uid

from lantern_bridge import health
from lantern_bridge import service_status as status
from lantern_bridge.admin.i18n import FR
from lantern_bridge.config import AccountPages, Config, ConfigError, FolderSource, GameRequestsPlan, Mqtt, parse_text
from lantern_bridge.connections import NTFY
from lantern_bridge.runtime import SourceState
from test_account_pages import HERE, _bridge, _browser, _operator, _signed
from test_admin import _csrf

DAY = 86400.0


def _states(app: Any) -> dict[str, str]:
    return {s.key: s.state for s in status.services(app.state.runtime)}


def _two(tmp_path: Path, **settings: Any) -> Any:
    """A bridge with two folders, the second named after somebody."""
    for name in ("games", "more"):
        (tmp_path / name).mkdir(exist_ok=True)
    sources = [FolderSource("games", tmp_path / "games"), FolderSource("zoe-nas", tmp_path / "more")]
    app = _bridge(tmp_path, sources=sources, **settings)
    app.state.runtime.cycle(batch=5)
    return app


# -- what it says ---------------------------------------------------------------------------------------------------


def test_a_bridge_that_works_has_every_service_working_or_off(tmp_path: Path) -> None:
    app = _two(tmp_path)
    states = _states(app)
    assert set(states.values()) == {"ok", "off"}
    assert {k for k, v in states.items() if v == "off"} == {
        *("atlas", "homebrew", "backup", "mqtt", "alerts", "webhooks", "mail", "signin")
    }
    board = app.state.runtime.services.refresh()
    assert board.state == "ok" and [name for name, _ in board.grouped()] == list(status.GROUPS)


def test_before_the_first_read_nothing_is_wrong_yet(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    states = _states(app)
    assert states["source:games"] == states["library"] == states["downloads"] == states["consoles"] == "wait"
    assert app.state.runtime.services.refresh().state == "wait"


def test_one_source_down_is_a_problem_and_all_of_them_stop_the_downloads(tmp_path: Path) -> None:
    app = _two(tmp_path)
    seen = app.state.runtime.stats.sources
    seen["zoe-nas"] = SourceState(reachable=False, error="no route to 192.0.2.4")
    states = _states(app)
    assert (states["source:zoe-nas"], states["source:games"]) == ("down", "ok")
    assert states["downloads"] == states["library"] == "part"
    assert app.state.runtime.services.refresh().state == "part"
    seen["games"] = SourceState(reachable=False, error="gone")
    assert _states(app)["downloads"] == "down" and app.state.runtime.services.refresh().state == "down"
    seen["games"] = SourceState(reachable=True, scanned=time.time(), degraded=True)
    assert _states(app)["source:games"] == "part"


def test_a_broken_index_stops_the_library(tmp_path: Path) -> None:
    app = _two(tmp_path)
    app.state.runtime.index_problems = ["the database is damaged"]
    states = _states(app)
    assert states["library"] == states["downloads"] == states["database"] == "down"


def test_a_service_that_is_off_is_not_down_and_what_is_behind_is_for_the_operators(tmp_path: Path) -> None:
    app = _two(tmp_path, requests=GameRequestsPlan(enabled=False))
    board = app.state.runtime.services.refresh()
    assert board.state == "ok"
    assert [s.key for s in board.off(False)] == ["requests", "atlas", "homebrew"]
    assert {"mqtt", "backup", "alerts", "mail"} <= {s.key for s in board.off(True)}


def test_the_links_of_the_bridge_are_checks_of_its_health_that_never_fail_it(tmp_path: Path) -> None:
    app = _two(tmp_path)
    runtime = app.state.runtime
    runtime.config.mqtt = Mqtt("192.0.2.9")
    assert _states(app)["mqtt"] == "wait"  # no answer yet
    runtime.publisher = SimpleNamespace(connected=False)
    runtime.notifier = SimpleNamespace()
    runtime.connections.aim({NTFY: "https://ntfy.example.org/shelf"})
    runtime.connections.note(NTFY, "ConnectError")
    runtime.releases = SimpleNamespace(status=lambda: [{"checked": 1.0, "error": "GitHub answered 500."}])
    runtime.unusable = {"messages": "messages.sqlite3"}
    states = _states(app)
    assert (states["mqtt"], states["alerts"], states["homebrew"], states["messages"]) == (
        "down",
        "part",
        "part",
        "down",
    )
    assert health.overall(health.run(runtime)) == health.WARN
    boss = _operator(app)
    home = boss.get("/admin/").text
    for text in ("The last alert did not leave", "The homebrew repositories cannot be read", "messages.sqlite3"):
        assert text in home
    assert "The broker does not answer, or refuses the bridge" in home
    runtime.publisher = SimpleNamespace(connected=True)
    runtime.connections.note(NTFY, None)
    runtime.releases = SimpleNamespace(status=lambda: [{"checked": 1.0, "error": "x"}, {"checked": 1.0, "error": ""}])
    states = _states(app)
    assert (states["mqtt"], states["alerts"], states["homebrew"]) == ("ok", "ok", "ok")
    runtime.publisher, runtime.releases, runtime.notifier = None, None, None
    store = runtime.webhooks.store
    hook = store.add("Script", "https://hooks.example.org/x", ("library.added",))
    assert _states(app)["webhooks"] == "ok"
    store.turn(hook.id, False, "failing")
    assert _states(app)["webhooks"] == "part"


def test_every_text_of_the_services_has_its_french() -> None:
    tree = ast.parse(Path(status.__file__).read_text())
    said = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.fullmatch(r"[A-Z][a-z].{2,80}", node.value)
    } - {ast.get_docstring(node) for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.ClassDef)}
    assert len(said) > 40 and sorted(t for t in said if t not in FR) == []


# -- who reads it ----------------------------------------------------------------------------------------------------


def test_by_default_whoever_signed_in_reads_it_and_nobody_else(tmp_path: Path) -> None:
    app = _two(tmp_path)
    page = _signed(app).get("/account/status")
    assert page.status_code == 200 and "Everything works." in page.text
    assert 'href="/account/me" aria-current="true"' in page.text  # one of the pages of My account
    stranger = _browser(app)
    assert stranger.get("/status").headers["location"] == "/account/status"
    assert stranger.get("/account/status").headers["location"] == "/account/login"
    plain = _browser(app, "http://bridge.example.org").get("/account/status")
    assert plain.status_code == 403 and "Console access" not in plain.text
    assert "/account/status" not in stranger.get("/", headers={"accept": "text/html"}).text


def test_opened_to_everyone_it_asks_for_no_account_even_over_http(tmp_path: Path) -> None:
    app = _two(tmp_path, status_page="everyone")
    for base in (HERE, "http://bridge.example.org"):
        page = _browser(app, base).get("/account/status")
        assert page.status_code == 200 and "Console access" in page.text and "Sign in" in page.text
    assert "/account/status" in _browser(app).get("/", headers={"accept": "text/html"}).text


def test_kept_for_the_operators_it_does_not_exist_for_the_accounts(tmp_path: Path) -> None:
    app = _two(tmp_path, status_page="admins")
    browser = _signed(app)
    assert browser.get("/account/status").status_code == browser.get("/status").status_code == 404
    assert "/account/status" not in browser.get("/account/me").text
    assert _operator(app).get("/admin/status").status_code == 200


def test_without_the_accounts_pages_only_the_operators_have_it(tmp_path: Path) -> None:
    app = _two(tmp_path, status_page="everyone", account_pages=AccountPages(enabled=False))
    browser = _browser(app)
    assert browser.get("/status").status_code == browser.get("/account/status").status_code == 404
    assert "/account/status" not in browser.get("/", headers={"accept": "text/html"}).text


def test_the_accounts_read_no_name_address_path_nor_error_and_the_operators_have_the_way_to_them(
    tmp_path: Path,
) -> None:
    app = _two(tmp_path)
    app.state.runtime.stats.sources["zoe-nas"] = SourceState(reachable=False, error="no route to 192.0.2.4")
    page = _signed(app).get("/account/status").text
    main = page.split("<main", 1)[1].split("</main>", 1)[0]
    assert "Source 2" in main and "does not work" in main
    for secret in ("zoe-nas", "192.0.2.4", "no route", str(tmp_path), "/admin/"):
        assert secret not in main
    theirs = _operator(app).get("/admin/status").text
    assert "<code>zoe-nas</code>" in theirs and 'href="/admin/sources"' in theirs
    assert "no route" in theirs and "Check that its machine is on" in theirs  # why, and what to do about it


def test_the_setting_is_read_written_and_changed_from_its_page(tmp_path: Path) -> None:
    uid = Config(uid=new_uid()).to_toml()
    assert parse_text(uid).status_page == "accounts"
    with pytest.raises(ConfigError, match="status_page"):
        parse_text(uid.replace('status_page = "accounts"', 'status_page = "friends"'))
    app = _two(tmp_path)
    boss = _operator(app)
    page = boss.get("/admin/config/access").text
    assert '<option value="accounts" selected' in page
    fields = {"csrf": _csrf(page), "admin_lan_only": "on", "account_pages": "on", "activity_days": "30"}
    boss.post("/admin/config/access", data={**fields, "status_page": "everyone"})
    assert 'status_page = "everyone"' in (tmp_path / "state" / "config.toml").read_text()


def test_without_account_pages_the_status_page_falls_back_to_the_operators(tmp_path: Path) -> None:
    app = _two(tmp_path)
    boss = _operator(app)
    fields = {"csrf": _csrf(boss.get("/admin/config/access").text), "admin_lan_only": "on", "activity_days": "30"}
    boss.post("/admin/config/access", data={**fields, "status_page": "accounts"})  # account_pages is off
    assert 'status_page = "admins"' in (tmp_path / "state" / "config.toml").read_text()


# -- what it costs and what it remembers -------------------------------------------------------------------------------


def test_a_crowd_costs_one_look(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _two(tmp_path, status_page="everyone")
    looks: list[int] = []
    real = health.run

    def counted(*args: Any) -> Any:
        looks.append(1)
        return real(*args)

    monkeypatch.setattr(health, "run", counted)
    browser = _browser(app)
    for _ in range(20):
        assert browser.get("/account/status").status_code == 200
    assert len(looks) == 1


def _service(state: str, key: str = "downloads") -> status.Service:
    return status.Service(key, 0, "Downloads", state)


def _book(tmp_path: Path, *steps: tuple[float, str]) -> status.Book:
    """A service looked at every minute, in the state of the last step begun."""
    book = status.Book(tmp_path / status.FILE, steps[0][0])
    for (began, state), (ended, _) in itertools.pairwise(steps):
        at = began
        while at < ended:
            book.write([_service(state)], at)
            at += 60
    book.write([_service(steps[-1][1])], steps[-1][0])
    return book


def test_an_incident_has_its_worst_state_and_a_short_one_is_left_out(tmp_path: Path) -> None:
    book = _book(
        tmp_path, (0, "ok"), (600, "part"), (720, "down"), (1800, "ok"), (3000, "part"), (3120, "ok"), (3600, "down")
    )
    assert book.since() == {"downloads": ("down", 3600)}
    assert book.incidents(3660) == [status.Incident("downloads", "down", 600, 1800)]  # the last is still short
    assert book.incidents(4000)[0] == status.Incident("downloads", "down", 3600, None)
    assert book.incidents(3600 + 31 * DAY)[1:] == []  # the old one is too old to be shown
    assert book.followed(4000) == 0 and book.followed(40 * DAY) == 10 * DAY


def test_what_is_being_read_again_keeps_its_state_and_a_stop_is_an_incident(tmp_path: Path) -> None:
    book = _book(tmp_path, (0, "ok"), (600, "wait"), (720, "ok"))
    assert book.since() == {"downloads": ("ok", 0)}
    book.close()
    book = status.Book(tmp_path / status.FILE, 900)  # a restart: too short to be told
    book.write([_service("wait")], 900)
    book.write([_service("ok")], 960)
    assert book.since() == {"downloads": ("ok", 0)} and book.incidents(960) == []
    book.write([_service("ok")], 5000)
    assert book.since() == {"downloads": ("ok", 5000)}
    assert book.incidents(5000) == [status.Incident(status.BRIDGE, "down", 960, 5000)]
    book.write([_service("off")], 5060)
    assert book.since() == {}


def test_the_history_forgets_after_ninety_days(tmp_path: Path) -> None:
    book = _book(tmp_path, (0, "down"), (600, "ok"))
    book.write([_service("ok")], 100 * DAY)
    with sqlite3.connect(tmp_path / status.FILE) as db:
        assert db.execute("SELECT count(*) FROM spells WHERE ended < ?", (10 * DAY,)).fetchone() == (0,)


def test_the_file_of_a_newer_bridge_is_left_alone_and_the_page_goes_on(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    file = tmp_path / "state" / status.FILE
    with sqlite3.connect(file) as db:
        db.execute("CREATE TABLE later (x)")
        db.execute("PRAGMA user_version = 2")
    before = file.read_bytes()
    app = _two(tmp_path)
    assert _signed(app).get("/account/status").status_code == 200
    app.state.runtime.services.close()
    assert file.read_bytes() == before


def test_the_page_tells_the_incidents_of_what_is_still_there(tmp_path: Path) -> None:
    app = _two(tmp_path)
    board = app.state.runtime.services
    now = time.time()
    board._book.close()
    (tmp_path / "state" / status.FILE).unlink()
    board._book = status.Book(tmp_path / "state" / status.FILE, now - 9000)
    for at, state in ((9000, "down"), (8800, "down"), (8600, "down"), (8400, "ok")):
        board._book.write([_service(state), _service(state, "source:removed")], now - at)
    board.refresh(now)
    main = _signed(app).get("/account/status").text.split("services-past", 1)[1]
    assert main.count("<li") == 2 and "The whole bridge" in main and "It did not work." in main
    assert "lasted 10" in main
