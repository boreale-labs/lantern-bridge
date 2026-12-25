# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The list of their games a person made on a web site, kept in their account (kept_lists.py): which sites, whose, what
two devices do to it, and what opening the page does not do."""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge import kept_lists, links
from lantern_bridge.config import SitesPlan
from test_account_pages import WORD, _bridge, _browser, _signed
from test_admin import _csrf
from test_share_list import _guarded

STATE, SITE = "n5Yw0Kq2Zr8Tb1Lx7cVd3f", "https://games.example.org"
OTHER = "https://other.example.org"
ON = SitesPlan(True, (SITE, OTHER))
QUERY = f"origin=https%3A%2F%2Fgames.example.org&state={STATE}"
LINK, PAGE = f"/account/site-list/open?{QUERY}", f"/account/site-list?{QUERY}"
HTML = {"accept": "text/html"}
LIST = {"schema": 1, "format": "atlas-library", "games": [{"key": "u/Q900001", "name": "Amber Lantern"}], "later": "é"}


def _me(client: Any) -> str:
    return str(_csrf(client.get("/account/me").text))


def _read(client: Any, **fields: str) -> Any:
    return client.post("/account/site-list/read", data={"csrf": _me(client), "origin": SITE, "state": STATE, **fields})


def _keep(client: Any, what: Any, token: str | None = None, page: str = PAGE, **headers: str) -> Any:
    said = {"x-csrf": _me(client), **({"if-match": f'"{token}"'} if token else {}), **headers}
    return client.put(page, content=what if isinstance(what, bytes) else json.dumps(what), headers=said)


def test_the_page_names_the_site_and_opening_it_does_nothing(tmp_path: Path) -> None:
    lea = _signed(_bridge(tmp_path, sites=ON))
    onward = lea.get(LINK, headers=HTML)
    assert onward.status_code == 200 and "set-cookie" not in onward.headers
    assert f"0;url=/account/site-list?{QUERY.replace('&', '&amp;')}" in onward.text
    page = lea.get(PAGE)
    assert page.status_code == 200 and "games.example.org</strong>" in page.text
    assert "data-send data-wait" in page.text and "keeps nothing from this site yet" in page.text
    for answer in (onward, page):
        _guarded(answer)
    assert "My lists from web sites" not in lea.get("/account/me").text


def test_two_devices_write_one_after_the_other_and_never_over_each_other(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    phone, desk = _signed(app), _browser(app)
    assert desk.post("/account/login", data={"name": "lea", "password": WORD}).status_code == 200
    first = _read(phone)
    _guarded(first)
    assert first.json() == {"token": None, "past": [], "list": None}
    one = _keep(phone, LIST).json()["token"]
    assert _keep(desk, LIST).status_code == 409  # it read nothing, and there is something now
    said = _read(desk).json()
    assert said == {"token": one, "past": [], "list": LIST}  # with what this version knows nothing of
    more = {**LIST, "games": [{"key": "u/Q900001"}, {"key": "switch/1"}]}
    two = _keep(desk, more, one).json()["token"]
    assert two != one and _keep(phone, LIST, one).status_code == 409
    assert _read(phone).json() == {"token": two, "past": [one], "list": more}
    assert _keep(phone, more, two).json()["token"] == two  # the same list is the same version
    page = phone.get(PAGE).text
    assert "from this site: 2." in page and "Amber" not in page


def test_it_is_the_accounts_and_the_sites_own(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea, zoe = _signed(app), _signed(app, "zoe")
    _keep(lea, LIST)
    assert _read(zoe).json()["list"] is None and _read(lea, origin=OTHER).json()["list"] is None
    app.state.accounts.delete_user("lea")
    assert app.state.accounts.lists.message(app.state.accounts.create_user("lea", ()), SITE)["list"] is None


WRONG: dict[str, Any] = {
    "nothing": b"",
    "a list": b"[]",
    "too deep": b"[" * 100_000,
    "no number": b'{"schema": 1, "format": "x", "games": [], "n": NaN}',
    "no end": b'{"schema": 1, "format": "x", "games": [], "n": 1e999}',
    "schema 0": {**LIST, "schema": 0},
    "schema true": {**LIST, "schema": True},
    "format": {**LIST, "format": "<b>"},
    "games": {**LIST, "games": ["u/Q1"]},
    "half a character": {**LIST, "name": "\ud800"},
    "too many": {**LIST, "games": [{}] * (kept_lists.MOST_GAMES + 1)},
}


@pytest.mark.parametrize("wrong", WRONG.values(), ids=WRONG)
def test_what_is_not_a_list_is_refused(tmp_path: Path, wrong: Any) -> None:
    lea = _signed(_bridge(tmp_path, sites=ON))
    assert _keep(lea, wrong).status_code == 400 and _read(lea).json()["list"] is None


def test_a_list_too_long_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lea = _signed(_bridge(tmp_path, sites=ON))
    monkeypatch.setattr(kept_lists, "MOST_BYTES", 20)
    assert _keep(lea, LIST).status_code == 413 and kept_lists.read(json.dumps(LIST).encode()) is None


def test_only_the_sites_of_the_list_and_only_from_our_own_page(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    query = QUERY.replace("games.", "evil.")
    for path in (f"/account/site-list/open?{query}", f"/account/site-list?{query}"):
        answer = lea.get(path, headers=HTML)
        assert answer.status_code == 403 and "Not kept for this site" in answer.text and "data-send" not in answer.text
    assert _read(lea, origin="https://evil.example.org").status_code == 403
    assert _keep(lea, LIST, page=f"/account/site-list?{query}").status_code == 403
    assert _read(lea, origin="*").status_code == 403 and _read(lea, csrf="x").status_code == 403
    assert _keep(lea, LIST, **{"x-csrf": "x"}).status_code == 403
    assert _keep(lea, LIST, origin=SITE).status_code == 403  # the site itself writes nothing
    foreign = lea.post(
        "/account/site-list/read", data={"csrf": _me(lea), "origin": SITE, "state": STATE}, headers={"origin": SITE}
    )
    assert foreign.status_code == 403
    assert _browser(app).put(PAGE, content="{}").headers["location"] == "/account/login"
    assert _read(lea).json()["list"] is None
    app.state.runtime.config.sites = SitesPlan(None, (SITE,))  # nobody chose, and the library is not open to everyone
    assert lea.get(PAGE, headers=HTML).status_code == 403 and _read(lea).status_code == 403


@pytest.mark.parametrize("path", ["/account/site-list/open", "/account/site-list"])
def test_a_wrong_address_is_refused_and_repeats_nothing(tmp_path: Path, path: str) -> None:
    lea = _signed(_bridge(tmp_path, sites=ON))
    for query in ("", f"{QUERY}&origin=https://boo.example.org", f"{QUERY}&platform=boo", "state=boo"):
        answer = lea.get(f"{path}?{query}", headers=HTML)
        assert answer.status_code == 400 and "boo" not in answer.text


def test_a_frozen_account_keeps_nothing_new(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    app.state.accounts.update_user("lea", state="frozen")
    assert "cannot keep a list for now" in lea.get(PAGE).text
    assert _read(lea).status_code == 403 and _keep(lea, LIST).status_code == 403


def test_signing_in_leads_back_to_the_page(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    _signed(app)
    browser = _browser(app)
    assert browser.get(PAGE).headers["location"] == "/account/login"
    asked = browser.get("/account/login")
    assert "Sign in to find your games on your other devices." in asked.text
    _guarded(asked)
    done = browser.post("/account/login", data={"name": "lea", "password": WORD})
    assert f"url=/account/site-list?{QUERY.replace('&', '&amp;')}" in done.text
    assert "lb_account_list" not in browser.cookies  # once


def test_its_person_sees_it_takes_it_away_and_erases_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    old = _keep(lea, LIST).json()["token"]
    assert "games.example.org</strong>" in lea.get("/account/me").text
    assert "My lists from web sites" in lea.get("/account/privacy").text
    with zipfile.ZipFile(io.BytesIO(lea.get("/account/export").content)) as archive:
        (kept,) = json.loads(archive.read("account.json"))["site_lists"]
    assert kept["site"] == SITE and kept["list"] == LIST
    app.state.runtime.config.sites = SitesPlan(False)  # also once the sites are off
    erased = lea.post("/account/site-list/erase", data={"csrf": _me(lea), "site": SITE})
    assert erased.headers["location"] == "/account/me?m=list_erased#content"
    app.state.runtime.config.sites = ON
    assert _read(lea).json() == {"token": None, "past": [], "list": None}
    assert _keep(lea, LIST).json()["token"] != old  # a device that knew the old one does not know this one


def test_the_versions_before_are_told_up_to_a_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kept_lists, "PAST", 2)
    app = _bridge(tmp_path)
    store, lea, tokens = app.state.accounts.lists, app.state.accounts.user("lea"), [None]
    for n in range(4):
        tokens.append(store.keep(lea, SITE, tokens[-1], b'{"n":%d}' % n, 0))
    assert store.message(lea, SITE)["past"] == [tokens[3], tokens[2]]
    with pytest.raises(kept_lists.Changed):
        store.keep(lea, SITE, None, b"{}", 0)


def test_a_file_of_a_newer_schema_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / kept_lists.FILE
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 9")
    db.close()
    before = path.read_bytes()
    assert kept_lists.open_lists(tmp_path) is None and path.read_bytes() == before


def test_the_address_is_read_as_it_is_written() -> None:
    asked = links.read_list_link(QUERY)
    assert asked is not None and links.list_query(asked) == QUERY
