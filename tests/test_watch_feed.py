# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The operator's own feed of what needs attention, and the list of everybody's feeds in the settings."""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from lantern.server.title_requests import StoredRequest

from lantern_bridge import second
from lantern_bridge.admin import presets, watching
from lantern_bridge.config import AccountPages, FeedsPlan
from lantern_bridge.notices import OPERATOR, Reader
from lantern_bridge.problems import FILE, SCHEMA, SETTLED, Watch
from lantern_bridge.runtime import SourceState
from test_account_pages import _bridge, _browser
from test_admin import PASSWORD, _colleague, _csrf

NS = {"a": "http://www.w3.org/2005/Atom"}
LAN, HOME = "https://bridge.lan", "192.168.1.9"  # the administration answers to no public name there
ADDRESS = re.compile(r"https://bridge\.lan(/feeds/[\w-]{43}\.atom)")


def _app(tmp_path: Path, **settings: Any) -> Any:
    settings.setdefault("feeds", FeedsPlan(True))
    app = _bridge(tmp_path, **settings)
    app.state.runtime.cycle()
    return app


def _boss(app: Any, name: str = "boss", role: str | None = None) -> TestClient:
    """An operator, signed in over HTTPS from the network of the bridge."""
    client, store = _browser(app, LAN, HOME), app.state.admin
    if role is not None:
        _colleague(app, name, role)
    elif code := store.setup_code():
        client.post("/admin/setup", data={"code": code, "name": name, "password": PASSWORD})
    assert client.post("/admin/login", data={"name": name, "password": PASSWORD}).status_code == 303
    return client


def _post(client: TestClient, path: str, **fields: str) -> Any:
    return client.post(path, data={"csrf": _csrf(client.get("/admin/me/feed").text), **fields})


def _made(client: TestClient) -> str:
    """The path of the feed this operator makes on their page."""
    page = _post(client, "/admin/me/feed")
    found = ADDRESS.search(page.text)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store" and found is not None, page.text
    return found[1]


def _read(app: Any, path: str) -> list[ElementTree.Element]:
    answer = _browser(app, LAN, HOME).get(path)
    assert answer.status_code == 200, answer.text
    return ElementTree.fromstring(answer.content).findall("a:entry", NS)


def _said(entries: list[ElementTree.Element], name: str) -> list[str]:
    return [str(e.findtext(f"a:{name}", None, NS)) for e in entries]


def _down(app: Any, back: bool = False) -> None:
    runtime = app.state.runtime
    state = SourceState(reachable=True) if back else SourceState(reachable=False, error="http://nas.lan/key=s3 refused")
    runtime.stats.sources["games"] = state


def _look(app: Any, at: float) -> None:
    runtime = app.state.runtime
    runtime.problems.look(*watching.now(runtime, [], False), at)


# -- the page, and the address it gives ------------------------------------------------------


def test_an_operator_makes_one_feed_renews_it_and_ends_it(tmp_path: Path) -> None:
    app = _app(tmp_path)
    boss = _boss(app)
    assert 'href="/admin/me/feed"' in boss.get("/admin/me/alerts").text
    path = _made(boss)
    page = boss.get("/admin/me/feed").text
    assert path not in page and "Address made" in page and "never" in page  # shown once
    assert _post(boss, "/admin/me/feed").status_code == 400  # they have it
    today = f'<time class="date" datetime="{time.strftime("%Y-%m-%d", time.gmtime())}">'
    assert _read(app, path) == [] and today in boss.get("/admin/me/feed").text
    assert today in boss.get("/admin/config/feeds").text
    found = ADDRESS.search(_post(boss, "/admin/me/feed/renew").text)
    assert found is not None and found[1] != path
    assert _browser(app, LAN, HOME).get(path).status_code == 404 and _read(app, found[1]) == []
    assert _post(boss, "/admin/me/feed/delete").status_code == 303
    assert _browser(app, LAN, HOME).get(found[1]).status_code == 404
    assert _post(boss, "/admin/me/feed/renew").status_code == 303  # nothing to renew
    kinds = [(e.kind, e.subject) for e in app.state.runtime.history.events() if e.kind.startswith("feed_")]
    assert sorted(kinds) == [("feed_created", "boss"), ("feed_deleted", "boss")]
    assert path[7:-5] not in repr(app.state.runtime.history.events())


def test_an_address_is_given_after_a_fresh_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(tmp_path)
    boss = _boss(app)
    late = SimpleNamespace(time=time.time, monotonic=lambda: time.monotonic() + second.FRESH_SECONDS)
    monkeypatch.setattr(second, "time", late)
    asked = _post(boss, "/admin/me/feed")
    assert ADDRESS.search(asked.text) is None and app.state.accounts.feeds.everyone() == []
    assert "Confirm that it is you" in asked.text


def test_a_post_without_the_word_of_the_page_changes_nothing(tmp_path: Path) -> None:
    app = _app(tmp_path)
    boss = _boss(app)
    path = _made(boss)
    for way in ("/admin/me/feed", "/admin/me/feed/renew", "/admin/me/feed/delete", "/admin/config/feeds/delete"):
        assert boss.post(way, data={"csrf": "x"}).status_code in (400, 403), way
        assert _browser(app, LAN, HOME).post(way).status_code in (303, 400, 401, 403), way
    assert _read(app, path) == []


def test_no_address_is_made_in_clear_nor_when_the_feeds_are_off(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _boss(app)
    clear = _browser(app, "http://bridge.lan", HOME)
    assert clear.post("/admin/login", data={"name": "boss", "password": PASSWORD}).status_code == 303
    assert "over HTTPS only" in clear.get("/admin/me/feed").text
    assert _post(clear, "/admin/me/feed").status_code == 303 and app.state.accounts.feeds.everyone() == []
    other = tmp_path / "off"
    other.mkdir()
    off = _app(other, feeds=FeedsPlan(False))
    boss = _boss(off)
    assert (
        "/admin/me/feed" not in boss.get("/admin/me/alerts").text and "feeds are off" in boss.get("/admin/me/feed").text
    )
    assert _post(boss, "/admin/me/feed").status_code == 303 and off.state.accounts.feeds.everyone() == []


# -- what it says ----------------------------------------------------------------------------


def test_a_problem_is_one_entry_which_says_when_it_is_over(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path, now = _made(_boss(app)), time.time() - 9000
    _down(app)
    for minute in range(0, 120, 5):
        _look(app, now + minute * 60)
    (going,) = _read(app, path)
    assert _said([going], "title") == ["The source games does not answer"]
    _down(app, back=True)
    _look(app, now + 7200)
    _look(app, now + 7200 + SETTLED)
    (over,) = _read(app, path)
    assert _said([over], "id") == _said([going], "id") and _said([over], "published") == _said([going], "published")
    assert _said([over], "title") == ["Over: The source games does not answer"]
    assert over.findtext("a:updated", None, NS) > going.findtext("a:updated", None, NS)  # type: ignore[operator]
    assert "It lasted 2\xa0h." in "".join(over.itertext())


def test_it_holds_no_name_no_address_and_no_words_of_an_error(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path = _made(_boss(app))
    _down(app)
    app.state.runtime.asks.add(
        StoredRequest("r1", "lea", "switch", "0100ABCD00020000", "open", "2026-12-20T10:00:00Z", name="Moss Garden")
    )
    app.state.runtime.backups = SimpleNamespace(error=f"{tmp_path}: disk", last=lambda: None)
    _look(app, time.time())
    text = _browser(app, LAN, HOME).get(path).text
    assert (
        "The scheduled backup failed" in text
        and "Game requests wait for an answer" in text
        and "Waiting now: 1." in text
    )
    for secret in ("nas.lan", "s3", "lea", "boss", "Moss", str(tmp_path), path[7:-5]):
        assert secret not in text, secret
    links = re.findall(r'<link href="([^"]+)"', text) + re.findall(r'href="([^"]+)"', text)
    assert links and all(link.startswith("https://bridge.lan/admin") for link in links)


def test_each_role_is_told_what_its_pages_show(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _boss(app)
    eye, hand = _made(_boss(app, "eye", "observer")), _made(_boss(app, "hand", "manager"))
    _down(app)
    app.state.runtime.asks.add(StoredRequest("r1", "lea", "switch", "0100ABCD00020000", "open", "2026-12-20T10:00:00Z"))
    _look(app, time.time())
    assert _said(_read(app, eye), "title") == ["The source games does not answer"]
    assert sorted(_said(_read(app, hand), "title")) == [
        "Game requests wait for an answer",
        "The source games does not answer",
    ]
    app.state.people.give(app.state.accounts.user("hand"), ("observer",))  # taken back: at the next reading
    assert _said(_read(app, hand), "title") == ["The source games does not answer"]


def test_it_is_written_in_the_language_of_its_page(tmp_path: Path) -> None:
    app = _app(tmp_path)
    boss = _boss(app)
    boss.cookies.set("lb_lang", "fr")
    path = _made(boss)
    _down(app)
    _look(app, time.time())
    text = _browser(app, LAN, HOME).get(path).text
    assert "La source games ne répond pas" in text and "À surveiller sur Test shelf" in text


# -- who reads it ----------------------------------------------------------------------------


def test_it_answers_where_the_administration_does(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path = _made(_boss(app))
    assert _browser(app, host="8.8.8.8").get(path).status_code == 404  # from the internet
    clear = _browser(app, "http://bridge.lan", HOME)
    assert clear.get(path).status_code == 404  # in clear over a network
    app.state.admin_pages.config.admin_lan_only = False
    assert _browser(app, host="8.8.8.8").get(path).status_code == 200
    app.state.admin_pages.config.feeds = FeedsPlan(False)
    assert _browser(app, host="8.8.8.8").get(path).status_code == 404


def test_it_does_not_need_the_pages_of_the_accounts(tmp_path: Path) -> None:
    app = _app(tmp_path, account_pages=AccountPages(enabled=False))
    boss = _boss(app)
    assert _read(app, _made(boss)) == []
    assert "only the administrators can make a feed" in boss.get("/admin/config/feeds").text


def test_somebody_who_goes_loses_it_and_a_later_account_of_that_name_too(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _boss(app)
    path, store = _made(_boss(app, "amy", "admin")), app.state.accounts.feeds
    app.state.people.give(app.state.accounts.user("amy"), ())  # no role any more
    assert _browser(app, LAN, HOME).get(path).status_code == 404
    app.state.admin_pages.lantern.delete_account("amy")
    _boss(app, "amy", "admin")
    assert _browser(app, LAN, HOME).get(path).status_code == 404 and store.everyone() == []  # it went with them


def test_one_from_a_provider_keeps_it_as_long_as_their_sign_in_vouches(tmp_path: Path) -> None:
    app = _app(tmp_path)
    who, notices = Reader(OPERATOR, "ann", "oidc"), app.state.admin_pages.events.notices
    secret, _ = app.state.accounts.feeds.watch(who, lang="en")
    reader = _browser(app, LAN, HOME)
    assert reader.get(f"/feeds/{secret}.atom").status_code == 404  # nobody vouched for them
    notices.store.vouch("ann", "oidc", "observer", time.time())
    assert reader.get(f"/feeds/{secret}.atom").status_code == 200
    notices.store.vouch("ann", "oidc", "observer", time.time() - 31 * 86400)
    assert reader.get(f"/feeds/{secret}.atom").status_code == 404


def test_the_feed_of_the_desk_and_the_feeds_of_the_account_stay_apart(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _boss(app)
    path, accounts = _made(_boss(app, "lea", "admin")), app.state.accounts
    accounts.feeds.create(accounts.user("lea"), "requests", lang="en")
    assert len(accounts.feeds.everyone()) == 2 and _read(app, path) == []
    app.state.people.give(accounts.user("lea"), ())  # the role goes: the feed of the desk with it, not the other
    assert _browser(app, LAN, HOME).get(path).status_code == 404
    app.state.admin_pages.events._swept = 0.0  # an hour later
    app.state.admin_pages.events.tidy()
    assert [f.kind for f in accounts.feeds.everyone()] == ["requests"]


def test_a_file_that_cannot_be_used_says_so(tmp_path: Path) -> None:
    app = _app(tmp_path)
    path, newer = _made(_boss(app)), tmp_path / FILE
    with sqlite3.connect(newer) as db:
        db.execute(f"PRAGMA user_version = {SCHEMA + 1}")
    db.close()
    app.state.runtime.problems.close()
    app.state.runtime.problems = Watch(newer)
    assert _browser(app, LAN, HOME).get(path).status_code == 503
    app.state.runtime.cycle()  # and stops nothing


# -- everybody's, in the settings ------------------------------------------------------------


def test_the_settings_list_every_feed_and_end_any_without_an_address(tmp_path: Path) -> None:
    app = _app(tmp_path)
    boss = _boss(app)
    mine, accounts = _made(boss), app.state.accounts
    secret, hers = accounts.feeds.create(accounts.user("lea"), "library", ("base",), lang="en")
    page = boss.get("/admin/config/feeds").text
    assert "Everybody" in page and "New in the library" in page and "/admin/accounts/lea" in page
    assert secret not in page and mine[7:-5] not in page and ">closed<" not in page
    accounts.update_user("lea", state="frozen")
    assert ">closed<" in boss.get("/admin/config/feeds").text
    gone = _post(boss, "/admin/config/feeds/delete", id=hers.id)
    assert gone.status_code == 303 and gone.headers["location"].startswith("/admin/config/feeds?m=feed_deleted")
    assert [f.account for f in accounts.feeds.everyone()] == ["boss"]
    assert _post(boss, "/admin/config/feeds/delete", id="f_none").status_code == 303
    events = [(e.kind, e.subject, e.actor) for e in app.state.runtime.history.events()]
    assert events.count(("feed_deleted", "lea", "boss")) == 1


def test_one_who_may_not_change_the_settings_ends_nobodys_feed(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _made(_boss(app))
    (feed,) = app.state.accounts.feeds.everyone()
    eye = _boss(app, "eye", "observer")
    assert _post(eye, "/admin/config/feeds/delete", id=feed.id).status_code == 403
    assert app.state.accounts.feeds.everyone() == [feed]


def test_a_thousand_feeds_are_shown_a_page_at_a_time(tmp_path: Path) -> None:
    app = _app(tmp_path)
    boss, accounts = _boss(app), app.state.accounts
    for n in range(300):
        accounts.create_user(f"p{n:03}", presets.PRESETS["full"])
        accounts.feeds.create(accounts.user(f"p{n:03}"), "requests", lang="en")
    page = boss.get("/admin/config/feeds").text
    assert 'data-label="Last read"' in page and page.count('data-label="Last read"') <= 100
    assert "p299" in boss.get("/admin/config/feeds?q=p299").text
