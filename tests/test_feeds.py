# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The RSS feeds: who reads one, what it shows, and that its address stays a secret."""

from __future__ import annotations

import io
import logging
import os
import re
import sqlite3
import stat
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

import pytest
import uvicorn
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.server.title_requests import StoredRequest
from uvicorn.logging import AccessFormatter

from lantern_bridge import logs, second
from lantern_bridge.admin import presets
from lantern_bridge.config import AccountPages, ApiPlan, ConfigError, FeedsPlan, parse_feeds
from lantern_bridge.feeds import atom, routes
from lantern_bridge.feeds.content import title_of
from lantern_bridge.feeds.store import FILE, MAX_FEEDS, SCHEMA, FeedError, FeedsOff, FeedStore
from lantern_bridge.sources.sheets import Sheet
from test_account_pages import HERE, WORD, _bridge, _browser, _operator, _pair, _post, _signed
from test_admin import _csrf

NS = {"a": "http://www.w3.org/2005/Atom"}
MOSS, KITE = "0100ABCD00020000", "0100ABCD00030000"
HOUR = 3600.0


def _app(tmp_path: Path, **settings: Any) -> Any:
    settings.setdefault("feeds", FeedsPlan(True))
    app = _bridge(tmp_path, **settings)
    app.state.runtime.cycle()
    return app


def _file(tmp_path: Path, name: str) -> Path:
    path = tmp_path / "games" / name
    path.write_bytes(name.encode() * 20)
    return path


def _came(app: Any, app_id: str, code: int, at: float) -> None:
    """Moves the day a version came."""
    with app.state.runtime.history._db as db:
        done = db.execute("UPDATE arrivals SET time = ? WHERE app_id = ? AND version_code = ?", (at, app_id, code))
        assert done.rowcount == 1
    app.state.runtime.projection.edition += 1


def _made(app: Any, kind: str = "library", name: str = "lea", **fields: str) -> str:
    """A feed made in the store: its path."""
    parts = ("base", "update", "dlc") if kind == "library" else ()
    secret, _ = app.state.accounts.feeds.create(
        app.state.accounts.user(name), kind, fields.get("parts", " ".join(parts)).split(), lang=fields.get("lang", "en")
    )
    return f"/feeds/{secret}.atom"


def _read(app: Any, path: str) -> ElementTree.Element:
    answer = _browser(app).get(path)
    assert answer.status_code == 200, answer.text
    return ElementTree.fromstring(answer.content)


def _titles(app: Any, path: str) -> list[str]:
    return [str(e.findtext("a:title", None, NS)) for e in _read(app, path).findall("a:entry", NS)]


def _ids(app: Any, path: str) -> list[str]:
    return [str(e.findtext("a:id", None, NS)) for e in _read(app, path).findall("a:entry", NS)]


def _ask(app: Any, ident: str, title: str = MOSS, status: str = "open", reason: str | None = None) -> None:
    store = app.state.runtime.asks
    store.add(StoredRequest(ident, "lea", "switch", title, "open", "2026-12-20T10:00:00Z", name="Moss Garden"))
    if status != "open":
        store.set_status(ident, status, reason=reason, updated="2026-12-21T10:00:00Z")


# -- the page, and the address it gives ------------------------------------------------------


def test_a_feed_is_made_on_the_page_shown_once_and_read_without_signing_in(tmp_path: Path) -> None:
    app = _app(tmp_path)
    browser = _signed(app)
    assert 'href="/account/feeds"' in browser.get("/account/me").text
    page = _post(browser, "/account/feeds", kind="library", base="on", dlc="on")
    found = re.search(r"https://bridge\.example\.org(/feeds/[\w-]{43}\.atom)", page.text)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store" and found is not None
    again = browser.get("/account/feeds").text
    assert "/feeds/" not in re.sub(r"/account/feeds\S*", "", again) and "Games, DLC" in again and "never" in again
    answer = _browser(app).get(found[1])
    assert answer.status_code == 200 and answer.headers["content-type"] == "application/atom+xml; charset=utf-8"
    assert answer.headers["referrer-policy"] == "no-referrer" and "noindex" in answer.headers["x-robots-tag"]
    assert "set-cookie" not in answer.headers and found[1] not in answer.text
    assert _titles(app, found[1]) == ["Moss Garden: new game"]
    assert "never" not in browser.get("/account/feeds").text  # the day it was read


def test_only_the_hash_of_an_address_is_kept_in_a_private_file(tmp_path: Path) -> None:
    app = _app(tmp_path)
    secret = _made(app)[7:-5]
    file = tmp_path / "state" / FILE
    assert os.name == "nt" or stat.S_IMODE(file.stat().st_mode) == 0o600  # Windows has no such modes
    app.state.accounts.feeds.close()
    assert secret.encode() not in b"".join(p.read_bytes() for p in (tmp_path / "state").glob(FILE + "*"))


def test_a_new_address_stops_the_old_one_and_shows_nothing_twice(tmp_path: Path) -> None:
    app = _app(tmp_path)
    browser, old = _signed(app), _made(app)
    before = _read(app, old)
    (feed,) = app.state.accounts.feeds.of(app.state.accounts.user("lea"))
    page = _post(browser, f"/account/feeds/{feed.id}/renew").text
    new = re.search(r"/feeds/[\w-]{43}\.atom", page)
    assert new is not None and new[0] != old and _browser(app).get(old).status_code == 404
    after = _read(app, new[0])
    assert [e.text for e in after.iterfind(".//a:id", NS)] == [e.text for e in before.iterfind(".//a:id", NS)]
    assert _post(browser, f"/account/feeds/{feed.id}/delete").status_code == 303
    assert _browser(app).get(new[0]).status_code == 404 and "no feed yet" in browser.get("/account/feeds").text


def test_a_feed_is_changed_by_its_own_person_with_their_page_alone(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path = _made(app)
    (feed,) = app.state.accounts.feeds.of(app.state.accounts.user("lea"))
    other = _signed(app, "zoe", "198.51.100.1")
    assert _post(other, f"/account/feeds/{feed.id}/renew").status_code == 303
    assert _post(other, f"/account/feeds/{feed.id}/delete").status_code == 303
    assert _signed(app).post(f"/account/feeds/{feed.id}/delete").status_code in (400, 403)  # no token of the page
    assert _browser(app).post(f"/account/feeds/{feed.id}/delete").status_code != 200
    assert _browser(app).get(path).status_code == 200


def test_an_address_is_given_after_a_fresh_check_of_the_person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An open session alone makes no address that would outlive it; deleting one stays quick."""
    app = _app(tmp_path)
    browser, path = _signed(app), _made(app, parts="dlc")
    late = SimpleNamespace(time=time.time, monotonic=lambda: time.monotonic() + second.FRESH_SECONDS)
    (feed,) = app.state.accounts.feeds.of(app.state.accounts.user("lea"))
    monkeypatch.setattr(second, "time", late)
    asked = _post(browser, f"/account/feeds/{feed.id}/renew")
    assert "Confirm that it is you" in asked.text and _browser(app).get(path).status_code == 200
    asked = _post(browser, "/account/feeds", kind="library", base="on")
    assert "Confirm that it is you" in asked.text and "/feeds/" not in asked.text.replace("/account/feeds", "")
    held = re.findall(r'name="held" value="([^"]+)"', asked.text)[0]
    done = browser.post("/account/feeds", data={"csrf": _csrf(asked.text), "held": held, "password": WORD})
    assert done.status_code == 200 and re.search(r"/feeds/[\w-]{43}\.atom", done.text)
    late.monotonic = lambda: time.monotonic() + 3 * second.FRESH_SECONDS
    assert _post(browser, f"/account/feeds/{feed.id}/delete").status_code == 303
    assert _browser(app).get(path).status_code == 404


def test_the_page_says_why_a_feed_is_refused(tmp_path: Path) -> None:
    app = _app(tmp_path)
    browser = _signed(app)
    assert "Choose at least one" in _post(browser, "/account/feeds", kind="library").text
    assert _post(browser, "/account/feeds", kind="library", base="on").status_code == 200
    twice = _post(browser, "/account/feeds", kind="library", base="on")
    assert twice.status_code == 400 and "already have this feed" in twice.text
    assert _post(browser, "/account/feeds", kind="admin").status_code == 403
    guest = _signed(app, "zoe", "198.51.100.1")  # a guest may not ask for games
    assert _post(guest, "/account/feeds", kind="requests").status_code == 403
    for parts in ("update", "dlc", "base update", "base dlc"):
        _made(app, parts=parts)
    assert len(app.state.accounts.feeds.of(app.state.accounts.user("lea"))) == MAX_FEEDS
    full = _post(browser, "/account/feeds", kind="requests")
    assert full.status_code == 400 and "as many feeds" in full.text


# -- who may still read it -------------------------------------------------------------------


def test_what_closes_an_account_closes_its_feeds_at_once(tmp_path: Path) -> None:
    app = _app(tmp_path)
    accounts, path = app.state.accounts, _made(app)

    def status() -> int:
        return int(_browser(app).get(path).status_code)

    accounts.update_user("lea", state="frozen")
    assert status() == 404
    assert "frozen" in _signed(app).get("/account/feeds").text
    accounts.update_user("lea", state="active")
    assert status() == 200
    accounts.update_user("lea", scopes=("requests",))
    assert status() == 404
    accounts.update_user("lea", scopes=presets.PRESETS["full"])
    assert status() == 200
    accounts.delete_user("lea")
    assert status() == 404
    accounts.create_user("lea", presets.PRESETS["full"])  # somebody else of that name
    assert status() == 404 and accounts.feeds.of(accounts.user("lea")) == []


def test_a_later_account_of_the_same_name_takes_no_feed_over(tmp_path: Path) -> None:
    """Even when the file could not be written as the first one was deleted."""
    app = _app(tmp_path)
    path = _made(app)
    with sqlite3.connect(tmp_path / "state" / FILE) as db:
        db.execute("UPDATE feeds SET account_created = '2025-01-01T00:00:00Z'")
    assert _browser(app).get(path).status_code == 404
    _made(app)
    assert _browser(app).get(path).status_code == 404


def test_feeds_that_are_off_answer_nothing_and_come_back(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path, browser = _made(app), _signed(app)
    app.state.runtime.config.feeds = FeedsPlan(False)
    assert _browser(app).get(path).status_code == 404
    page = browser.get("/account/feeds").text
    assert "gives no feed any more" in page and "Create the feed" not in page and "/delete" in page
    app.state.runtime.config.feeds = FeedsPlan(True)
    app.state.runtime.config.account_pages = AccountPages(enabled=False)
    assert _browser(app).get(path).status_code == 404
    app.state.runtime.config.account_pages = AccountPages()
    assert _browser(app).get(path).status_code == 200


def test_without_the_setting_there_is_no_page_and_no_card(tmp_path: Path) -> None:
    app = _app(tmp_path, feeds=FeedsPlan())
    browser = _signed(app)
    assert browser.get("/account/feeds").status_code == 404 and "/account/feeds" not in browser.get("/account/me").text


def test_a_feed_is_not_given_in_clear_over_a_network(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path = _made(app)
    assert _browser(app, "http://bridge.example.org").get(path).status_code == 404
    assert _browser(app, "http://127.0.0.1:8080", "127.0.0.1").get(path).status_code == 200


# -- what it shows ---------------------------------------------------------------------------


def _shown(app: Any, token: str) -> set[str]:
    """The games a console of this account sees."""
    console = TestClient(
        app, base_url="https://testserver", client=("203.0.113.50", 1), headers={"authorization": f"Bearer {token}"}
    )
    items = console.get("/api/lantern/v1/apps?platform=switch").json()["items"]
    return {one["title_id"] for one in items}


@pytest.mark.parametrize("cap", [None, RatingCap(age=18), RatingCap(age=12), RatingCap(age=12, unrated="hide")])
def test_a_feed_shows_what_the_consoles_show_with_the_age_limit(tmp_path: Path, cap: RatingCap | None) -> None:
    app = _app(tmp_path)
    games = {"Moss Garden": MOSS, "Kite Race": KITE, "Dark Mill": "0100ABCD00040000"}
    for name, title in games.items():
        _file(tmp_path, f"{name} [{title}][v0].nsp")
    app.state.runtime.cycle()
    projection = app.state.runtime.projection
    projection.sheets["games"] = {
        KITE: Sheet(KITE, ratings=(("PEGI", "7"),)),
        "0100ABCD00040000": Sheet("0100ABCD00040000", ratings=(("PEGI", "18"),)),
    }
    projection.refresh()
    path = _made(app)
    assert len(_titles(app, path)) == 3
    app.state.accounts.update_user("lea", rating_cap=cap)
    token = _pair(app, "lea", "Switch", ("library",))
    seen = {title.split(":")[0] for title in _titles(app, path)}
    assert {games[name] for name in seen} == _shown(app, token)
    assert ("Dark Mill" in seen) == (cap is None or cap.age == 18)
    assert ("Moss Garden" in seen) == (cap is None or cap.unrated != "hide")


def test_the_strictest_limit_holds_for_a_feed_and_for_a_token_alike(tmp_path: Path) -> None:
    """Neither says which console it stands for: what one of them hides, both hide."""
    app = _app(tmp_path, api=ApiPlan(enabled=True, lan_only=False, member_rights=("library.read",)))
    projection = app.state.runtime.projection
    projection.sheets["games"] = {MOSS: Sheet(MOSS, ratings=(("PEGI", "16"),))}
    projection.refresh()
    path, accounts = _made(app), app.state.accounts
    lea = accounts.user("lea")
    secret, _ = accounts.tokens.create(
        "script", ("library.read",), made_by="lea", days=30, owner=lea, member_rights=("library.read",)
    )

    def both() -> tuple[int, int]:
        answer = _browser(app).get("/api/bridge/v1/library/titles", headers={"authorization": f"Bearer {secret}"})
        assert answer.status_code == 200, answer.text
        return len(_titles(app, path)), answer.json()["total"]

    assert both() == (1, 1)
    accounts.issue("lea", "Big one", ("library",), rating_cap=RatingCap(age=16))
    assert both() == (1, 1)
    _, small = accounts.issue("lea", "Kids", ("library",), rating_cap=RatingCap(age=7))
    accounts.issue("lea", "Living room", ("library",))
    assert both() == (0, 0)
    accounts.revoke(small.id)
    assert both() == (1, 1)
    accounts.update_user("lea", rating_cap=RatingCap(age=12))
    assert both() == (0, 0)


def test_the_two_lists_for_two_limits_are_not_mixed(tmp_path: Path) -> None:
    """Lists are shared between people: only between those who may see the same."""
    app = _app(tmp_path)
    hers, his = _made(app), _made(app, name="zoe")
    app.state.accounts.update_user("zoe", rating_cap=RatingCap(age=12, unrated="hide"))
    assert [_titles(app, path) for path in (hers, his, hers)] == [["Moss Garden: new game"], [], _titles(app, hers)]
    app.state.accounts.update_user("zoe", rating_cap=None)
    assert _titles(app, his) == ["Moss Garden: new game"]


def test_what_comes_within_an_hour_is_one_entry_that_stays_itself(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path, now = _made(app), time.time()
    _came(app, MOSS, 0, now - 3 * HOUR)
    first = _ids(app, path)
    update = _file(tmp_path, "Moss Garden [0100ABCD00020800][v65536].nsp")
    _file(tmp_path, "Moss Garden DLC [0100ABCD00021001][v0].nsp")
    app.state.runtime.cycle()
    _came(app, "0100ABCD00020800", 65536, now - 2.5 * HOUR)
    _came(app, "0100ABCD00021001", 0, now - 2.2 * HOUR)
    (entry,) = _read(app, path).findall("a:entry", NS)
    assert entry.findtext("a:id", None, NS) == first[0], "an entry that changes must stay the same one"
    assert entry.findtext("a:title", None, NS) == "Moss Garden: new game"
    assert "1 DLC" in str(entry.findtext("a:summary", None, NS))
    assert str(entry.findtext("a:published", None, NS)) < str(entry.findtext("a:updated", None, NS))
    # the next update, a day later, is news of its own
    _file(tmp_path, "Moss Garden [0100ABCD00020800][v131072].nsp")
    app.state.runtime.cycle()
    ids = _ids(app, path)
    assert len(ids) == 2 and ids[1] == first[0]
    assert _titles(app, path)[0].startswith("Moss Garden: update")
    # a part that goes takes nothing else with it, and a better name makes no new entry
    update.unlink()
    app.state.runtime.projection.sheets["games"] = {MOSS: Sheet(MOSS, name="Moss Garden Deluxe")}
    app.state.runtime.cycle()
    app.state.runtime.projection.refresh()
    assert _ids(app, path)[-1] == first[0] and "Deluxe" in _titles(app, path)[-1]
    assert _titles(app, _made(app, parts="dlc")) == ["Moss Garden Deluxe: 1 DLC"]


def test_what_left_the_library_leaves_the_feed(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path = _made(app)
    assert len(_titles(app, path)) == 1
    (tmp_path / "games" / "Moss Garden [0100ABCD00020000][v0].nsp").unlink()
    app.state.runtime.cycle()
    assert _titles(app, path) == []


def test_a_library_that_was_there_before_the_dates_is_not_news(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with app.state.runtime.history._db as db:
        db.execute("UPDATE arrivals SET time = NULL")
    feed = _read(app, _made(app))
    assert feed.findall("a:entry", NS) == [] and feed.findtext("a:updated", None, NS)


def test_a_feed_stays_short(tmp_path: Path) -> None:
    app = _app(tmp_path)
    for n in range(60):
        _file(tmp_path, f"Game {n} [0100BBBB{n:04X}0000][v0].nsp")
    app.state.runtime.cycle(batch=100)
    assert len(_titles(app, _made(app))) == 50


def test_the_answers_to_the_requests(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path = _made(app, "requests")
    _ask(app, "r_1")
    assert _titles(app, path) == []  # no answer yet
    _ask(app, "r_2", KITE, "declined", "Not in our region <yet>")
    _ask(app, "r_3", "0100ABCD00050000", "done")
    feed = _read(app, path)
    assert feed.findtext("a:title", None, NS) == "My requests on Test shelf"
    assert sorted(_titles(app, path)) == ["Moss Garden: added", "Moss Garden: request declined"]
    assert "Not in our region <yet>" in [e.findtext("a:summary", None, NS) for e in feed.findall("a:entry", NS)]
    ids = _ids(app, path)
    app.state.runtime.asks.set_status("r_2", "declined", reason="Another reason", updated="2026-12-22T10:00:00Z")
    assert sorted(_ids(app, path)) == sorted(ids)
    app.state.accounts.update_user("lea", scopes=("library",))
    assert _browser(app).get(path).status_code == 404


def test_a_feed_is_written_in_the_language_of_its_page(tmp_path: Path) -> None:
    app = _app(tmp_path)
    feed = _read(app, _made(app, lang="fr"))
    assert feed.get("{http://www.w3.org/XML/1998/namespace}lang") == "fr"
    assert feed.findtext("a:title", None, NS) == "Nouveautés de Test shelf"


def test_the_document_holds_any_name() -> None:
    entry = atom.Entry("k", "A & B <c> \x00\x0b\ud800 \U0001f3ae", "]]>", 1.0, 2.0, "/account?a=1&b=2")
    text = atom.document(
        [entry], server="u", ident="f", title='"T"', author="<S>", lang="ja", base="https://h", page="/a", since=0
    )
    feed = ElementTree.fromstring(text.encode())
    assert feed.findtext("a:entry/a:title", None, NS) == "A & B <c> \ufffd\ufffd\ufffd \U0001f3ae"
    assert feed.findtext("a:updated", None, NS) == "1970-01-01T00:00:02Z"
    assert atom.identifier("u", "a") == atom.identifier("u", "a") != atom.identifier("v", "a")


def test_the_title_a_version_belongs_to() -> None:
    assert [title_of(i) for i in (MOSS, "0100ABCD00020800", "0100ABCD00021001", "nx")] == [MOSS, MOSS, MOSS, "nx"]


# -- a thousand readers, and those who guess -------------------------------------------------


def test_a_reader_that_comes_back_is_told_nothing_changed(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path, reader = _made(app), _browser(app)
    answer = reader.get(path)
    tag = answer.headers["etag"]
    assert answer.headers["cache-control"] == "private, max-age=900"
    for said in (tag, f"W/{tag}", f'"other", {tag}', "*"):
        same = reader.get(path, headers={"if-none-match": said})
        assert same.status_code == 304 and same.content == b"" and same.headers["etag"] == tag
    head = reader.head(path)
    assert head.status_code == 200 and head.headers["etag"] == tag and head.content == b""
    _file(tmp_path, f"Kite Race [{KITE}][v0].nsp")
    app.state.runtime.cycle()
    changed = reader.get(path, headers={"if-none-match": tag})
    assert changed.status_code == 200 and "Kite Race" in changed.text


def test_the_list_is_made_once_until_the_library_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(tmp_path)
    paths, history = [_made(app), _made(app, name="zoe")], app.state.runtime.history
    calls: list[int] = []
    before = history.latest_arrivals

    def counted(count: int) -> Any:
        calls.append(count)
        return before(count)

    monkeypatch.setattr(history, "latest_arrivals", counted)
    for path in paths * 3:
        assert len(_titles(app, path)) == 1
    app.state.runtime.cycle()  # a scan that finds nothing new
    assert len(_titles(app, paths[0])) == 1 and len(calls) == 1
    _file(tmp_path, f"Kite Race [{KITE}][v0].nsp")
    app.state.runtime.cycle()
    assert len(_titles(app, paths[0])) == 2 and len(calls) == 2


def test_one_who_guesses_is_slowed_down_and_blocks_no_reader(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path, client = _made(app), _browser(app)
    codes = [client.get(f"/feeds/{'x' * 42}{n % 10}.atom").status_code for n in range(routes.WRONG[0] + 1)]
    assert codes == [404] * routes.WRONG[0] + [429]
    assert client.get("/feeds/short").headers["retry-after"]
    assert client.get(path).status_code == 200


def test_a_feed_read_without_end_is_slowed_down(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path, client = _made(app), _browser(app)
    codes = [client.get(path).status_code for _ in range(routes.RATE[0] + 1)]
    assert codes == [200] * routes.RATE[0] + [429]


# -- the address stays a secret --------------------------------------------------------------


def test_the_address_is_in_no_log(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    app = _app(tmp_path)
    path, client = _made(app), _browser(app)
    secret = path[7:-5]
    paths = [path, path[:-5], f"//feeds/{secret}.atom", f"/Feeds/{secret}", f"/account/feeds/{secret}"]
    paths += [f"/%66eeds/{secret}.atom", f"/feeds%2F{secret}.atom", f"/admin?next=%2ffeeds%2f{secret}"]
    logs.install(logs.LogRing())
    uvicorn.Config(app)  # sets the logs of uvicorn, as at each start
    written = io.StringIO()
    handler = logging.StreamHandler(written)
    handler.setFormatter(AccessFormatter("%(client_addr)s %(request_line)s %(status_code)s", use_colors=False))
    access = logging.getLogger("uvicorn.access")
    access.addHandler(handler)
    try:
        for sent in paths:
            access.info('%s - "%s %s HTTP/%s" %d', "203.0.113.9:1", "GET", sent, "1.1", 200)
            client.get(HERE + sent)  # a path that begins with // would name another host
    finally:
        access.removeHandler(handler)
    assert written.getvalue().count("… ") == len(paths)
    said = written.getvalue() + caplog.text + repr(list(app.state.runtime.traffic.recent))
    assert secret not in said
    boss = _operator(app)
    for page in ("/admin/logs", "/admin/activity/traffic", "/admin/diagnostic", "/admin/activity"):
        answer = boss.get(page)
        assert answer.status_code == 200 and secret not in answer.text, page


def test_the_copy_of_an_account_lists_its_feeds_without_their_address(tmp_path: Path) -> None:
    app = _app(tmp_path)
    secret = _made(app, parts="base")[7:-5]
    browser = _signed(app)
    copy = browser.get("/account/export")
    with zipfile.ZipFile(io.BytesIO(copy.content)) as archive:
        text = archive.read("account.json").decode()
    assert '"feeds"' in text and '"library"' in text and secret not in text


# -- the file and the settings ---------------------------------------------------------------


def test_a_file_of_a_newer_version_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / FILE
    with sqlite3.connect(path) as db:
        db.execute(f"PRAGMA user_version = {SCHEMA + 1}")
    before = path.read_bytes()
    store = FeedStore(path)
    assert store.locked is not None and path.read_bytes() == before
    with pytest.raises(FeedsOff):
        store.find("x" * 43)
    store.forget("lea")
    (tmp_path / "other").mkdir()
    app = _app(tmp_path / "other")
    app.state.accounts.feeds = store
    assert _browser(app).get(f"/feeds/{'x' * 43}.atom").status_code == 503
    page = _post(_signed(app), "/account/feeds", kind="library", base="on")
    assert page.status_code == 503 and "cannot be read or written" in page.text


def test_a_feed_nobody_offers_is_not_made(tmp_path: Path) -> None:
    app = _app(tmp_path)
    store, lea, zoe = app.state.accounts.feeds, app.state.accounts.user("lea"), app.state.accounts.user("zoe")
    for kind, parts in (("bridge", ()), ("library", ("homebrew",)), ("requests", ("base",))):
        with pytest.raises(ValueError, match="no such feed"):
            store.create(lea, kind, parts, lang="en")
    with pytest.raises(FeedError, match="may not have"):
        store.create(zoe, "requests", lang="en")


def test_the_setting_turns_the_feeds_on_and_keeps_what_it_does_not_know(tmp_path: Path) -> None:
    app = _app(tmp_path, feeds=FeedsPlan(False, {"later": 1}))
    boss = _operator(app)
    assert "RSS feeds" in boss.get("/admin/config").text
    page = boss.get("/admin/config/feeds")
    assert page.status_code == 200
    done = boss.post("/admin/config/feeds", data={"csrf": _csrf(page.text), "feeds": "on"})
    assert done.status_code == 303, done.text
    assert app.state.runtime.config.feeds == FeedsPlan(True, {"later": 1})


def test_the_setting_is_checked() -> None:
    assert parse_feeds(None) == FeedsPlan()
    wrongs: list[object] = [[], {"enabled": "yes"}]
    for wrong in wrongs:
        with pytest.raises(ConfigError):
            parse_feeds(wrong)
    assert FeedsPlan(True, {"later": 1}).table() == {"later": 1, "enabled": True}
