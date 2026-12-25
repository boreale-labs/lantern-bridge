# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A game chosen on a web site (Lantern spec § 24.1): what its address may say, the way through the sign-in, what the
page shows and hides, and the wishes it leads to."""

from __future__ import annotations

import io
import json
import re
import sqlite3
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.server.sqlite_sync import SqliteSync
from lantern.sync import ms

from lantern_bridge import links, wish_list
from lantern_bridge.config import AccountPages
from test_account_pages import WORD, _bridge, _browser, _console, _pair, _post, _signed

HERE, GONE, OTHER = "0100ABCD00020000", "0100ABCD00090000", "0100ABCD000A0000"
LINK = "/.well-known/lantern-title?platform=switch&title_id="
PAGE = "/account/game?platform=switch&title_id="
EIGHT = ",".join(f"x{n}" for n in range(8))


@pytest.mark.parametrize(
    ("query", "read"),
    [
        (f"platform=switch&title_id={HERE}", ("switch", (HERE,))),
        (f"platform=switch&title_id={HERE},{GONE}", ("switch", (HERE, GONE))),
        (f"title_id={HERE}%2C{GONE}&platform=switch", ("switch", (HERE, GONE))),
        (f"platform=switch&title_id={HERE}&utm_source=x&next=https://games.example.org", ("switch", (HERE,))),
        ("platform=android&title_id=org.example.frostlinetales", ("android", ("org.example.frostlinetales",))),
        ("platform=wiiu&title_id=00050000101C9400", ("wiiu", ("00050000101C9400",))),
        (f"platform=wiiu&title_id={EIGHT}", ("wiiu", tuple(EIGHT.split(",")))),
        (f"platform=wiiu&title_id={EIGHT},x8", None),
        (f"title_id={HERE}", None),
        ("platform=switch", None),
        ("platform=switch&title_id=", None),
        (f"platform=switch&platform=switch&title_id={HERE}", None),
        (f"platform=switch&title_id={HERE}&title_id={GONE}", None),
        (f"platform=switch&title_id={HERE},{HERE}", None),
        (f"platform=switch&title_id={HERE},", None),
        ("platform=switch&title_id=0100ABCD00020800", None),
        ("platform=switch&title_id=0100abcd00020000", None),
        (f"platform=Switch&title_id={HERE}", None),
        ("platform=web&title_id=x", None),
        ("platform=wiiu&title_id=%3Cimg%20src%3Dx%3E", None),
        ("platform=wiiu&title_id=%FF", None),
        (f"platform=switch&title_id={HERE}" + "&x=1" * 40, None),
        ("", None),
    ],
)
def test_the_address_is_read_as_the_text_says(query: str, read: Any) -> None:
    assert links.read_title(query) == read
    if read is not None:
        assert links.read_title(links.title_query(*read)) == read


def _guarded(answer: Any) -> None:
    said = answer.headers
    assert "frame-ancestors 'none'" in said["content-security-policy"] and said["cache-control"] == "no-store"
    assert said["referrer-policy"] == "same-origin" and "access-control-allow-origin" not in said


def test_the_link_leads_to_a_page_of_our_own_and_says_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _browser(app)
    pages = []
    for title_id in (HERE, GONE):
        answer = browser.get(LINK + title_id + "&next=https://games.example.org/", headers={"accept": "text/html"})
        assert answer.status_code == 200 and "set-cookie" not in answer.headers
        _guarded(answer)
        assert f'content="0;url=/account/game?platform=switch&amp;title_id={title_id}"' in answer.text
        assert "games.example.org" not in answer.text and "Moss Garden" not in answer.text
        pages.append(answer.text.replace(title_id, "ID"))
    assert pages[0] == pages[1]
    assert browser.post(LINK + HERE).status_code == 405


@pytest.mark.parametrize("path", ["/.well-known/lantern-title", "/account/game"])
def test_a_wrong_address_is_refused_and_repeats_nothing(tmp_path: Path, path: str) -> None:
    browser = _signed(_bridge(tmp_path))
    for query in ("platform=switch&title_id=%3Cb%3Eboo", "platform=boo%FF&title_id=boo", "title_id=boo", ""):
        answer = browser.get(f"{path}?{query}", headers={"accept": "text/html"})
        assert answer.status_code == 400 and "boo" not in answer.text and "This link does not work" in answer.text
        _guarded(answer)


def test_the_handshake_says_it_to_everybody_and_not_when_the_pages_are_off(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _console(app, _pair(app, "lea", "Kitchen Switch", ("library",)))
    for client in (_browser(app), console):
        assert client.get("/.well-known/lantern").json()["pages"] == ["title"]
    (tmp_path / "off").mkdir()
    off = _browser(_bridge(tmp_path / "off", account_pages=AccountPages(enabled=False)))
    assert "pages" not in off.get("/.well-known/lantern").json()
    assert off.get(LINK + HERE).status_code == 404


def test_signing_in_leads_back_to_the_game(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _signed(app)
    browser = _browser(app)
    sent = browser.get(f"{PAGE}{HERE},{GONE}&m=wish_added")
    assert sent.headers["location"] == "/account/login"
    assert "samesite=lax" in sent.headers["set-cookie"].lower() and "httponly" in sent.headers["set-cookie"].lower()
    assert "Sign in to see the game you chose." in browser.get("/account/login").text
    done = browser.post("/account/login", data={"name": "lea", "password": WORD})
    assert f"url=/account/game?platform=switch&amp;title_id={HERE},{GONE}" in done.text
    assert "lb_account_game" not in browser.cookies  # once
    app.state.runtime.cycle()
    assert "Moss Garden" in browser.get(f"{PAGE}{HERE},{GONE}").text
    # what the cookie holds is read as any address: nothing else can be led to
    again = _browser(app)
    again.cookies.set("lb_account_game", "https://games.example.org", domain="bridge.example.org", path="/account")
    assert "games.example.org" not in again.post("/account/login", data={"name": "lea", "password": WORD}).text


def test_the_latest_of_a_device_and_a_game_wins(tmp_path: Path) -> None:
    browser = _browser(_bridge(tmp_path))
    browser.get(PAGE + HERE)
    browser.get("/account/pair?code=ABCDEFGH")
    assert "lb_account_game" not in browser.cookies and "lb_account_pair" in browser.cookies
    browser.get(PAGE + HERE)
    assert "lb_account_game" in browser.cookies and "lb_account_pair" not in browser.cookies


def _card(client: TestClient, ids: str) -> str:
    page = client.get(PAGE + ids)
    assert page.status_code == 200
    _guarded(page)
    text = re.sub(r"[0-9A-Za-z_-]{40,}", "CSRF", page.text)
    return text[text.index('<main id="content"') : text.index("</main>")]


def test_a_game_of_the_library_is_shown_with_what_is_there(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _signed(app)
    app.state.runtime.cycle()
    card = _card(lea, f"{GONE},{HERE}")
    assert "Moss Garden" in card and "On this server" in card and "400\u00a0B" in card
    assert "Add to my wishes" in card and "Ask for this game" not in card and "Not on this server" not in card


def test_a_hidden_game_is_as_one_that_is_not_there(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _signed(app)
    app.state.runtime.cycle()
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=7, unrated="hide"))
    hidden, absent = _card(lea, HERE), _card(lea, GONE)
    assert hidden.replace(HERE, "ID") == absent.replace(GONE, "ID") and "Moss Garden" not in hidden
    images = [lea.get(f"/account/game/{i}/image") for i in (HERE, GONE)]
    assert images[0].status_code == images[1].status_code == 404 and images[0].content == images[1].content
    for title_id in (HERE, GONE):  # nor by what asking or wishing answers
        for act, more in (("ask", {}), ("wish", {"wished": "yes"})):
            page = {"platform": "switch", "ids": title_id, "id": title_id, **more}
            assert _post(lea, f"/account/game/{act}", **page).status_code == 303
    for path in ("/account/requests", "/account/wishes"):
        text = lea.get(path).text
        assert "Moss Garden" not in text and HERE in text and GONE in text
    kept = app.state.runtime.requests.requests("lea")
    assert [r.name for r in kept] == [None, None]
    assert "Moss Garden" not in lea.get("/account/game?platform=switch&title_id=" + HERE).text


def test_asking_for_a_game(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _signed(app)
    fields = {"platform": "switch", "ids": f"{GONE},{OTHER}", "id": GONE}
    assert "Ask for this game" in _card(lea, f"{GONE},{OTHER}")
    assert app.state.runtime.requests.requests("lea") == []  # opening changed nothing
    done = _post(lea, "/account/game/ask", **fields)
    assert done.headers["location"] == f"{PAGE}{GONE},{OTHER}&m=request_made#content"
    assert "The request is sent." in lea.get(done.headers["location"]).text
    assert [r.title_id for r in app.state.runtime.requests.requests("lea")] == [GONE]
    # by whichever of its ids it comes back
    card = _card(lea, f"{OTHER},{GONE}")
    assert "Asked for: waiting for an answer" in card and "Ask for this game" not in card
    assert _post(lea, "/account/game/ask", **fields).status_code == 303
    assert len(app.state.runtime.requests.requests("lea")) == 1


def test_nothing_is_done_without_the_sessions_own_value_and_our_own_page(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _signed(app)
    fields = {"platform": "switch", "ids": GONE, "id": GONE, "wished": "yes", "key": f"switch/{GONE}"}
    csrf = re.search(r'name="csrf" value="([^"]+)"', lea.get("/account").text)
    assert csrf is not None
    for path in ("/account/game/ask", "/account/game/wish", "/account/wishes/remove"):
        assert lea.post(path, data=fields).status_code == 403
        foreign = {"origin": "https://games.example.org"}
        assert lea.post(path, data={**fields, "csrf": csrf.group(1)}, headers=foreign).status_code == 403
        assert _browser(app).post(path, data=fields).headers["location"] == "/account/login"
    # an id that is not on the page, or a page that is none
    for wrong in ({"id": OTHER}, {"ids": "boo"}, {"platform": "web"}):
        assert _post(lea, "/account/game/ask", **{**fields, **wrong}).status_code == 403
        assert _post(lea, "/account/game/wish", **{**fields, **wrong}).status_code == 403
    assert app.state.runtime.requests.requests("lea") == []
    assert wish_list.wishes(app.state.accounts.sync, "lea") == []


def test_what_an_account_may_not_do_has_no_button_and_no_effect(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    lea = _signed(app)
    fields = {"platform": "switch", "ids": GONE, "id": GONE, "wished": "yes"}
    accounts.update_user("lea", scopes=("library",))
    card = _card(lea, GONE)
    assert "Ask for this game" not in card and "Add to my wishes" not in card
    assert _post(lea, "/account/game/ask", **fields).status_code == 403
    assert _post(lea, "/account/game/wish", **fields).status_code == 403
    accounts.update_user("lea", scopes=("library", "requests", "sync.write"), state="frozen")
    card = _card(lea, GONE)
    assert "Your account is frozen" in card and "data-wait" not in card
    assert _post(lea, "/account/game/ask", **fields).status_code == 403


def test_a_wish_is_the_same_on_the_pages_and_on_the_consoles(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _signed(app)
    app.state.runtime.cycle()
    fields = {"platform": "switch", "ids": HERE, "id": HERE}
    assert "You have no wish yet." in lea.get("/account/wishes").text
    assert _post(lea, "/account/game/wish", wished="yes", **fields).headers["location"].endswith("m=wish_added#content")
    assert "Remove from my wishes" in _card(lea, HERE)
    page = lea.get("/account/wishes").text
    assert "Moss Garden" in page and f"/account/game?platform=switch&amp;title_id={HERE}" in page
    console = _console(app, _pair(app, "lea", "Kitchen Switch", ("sync.read", "sync.write")))
    read = console.get("/api/lantern/v1/sync/wishes").json()
    assert [i["value"] for i in read["items"]] == [{"platform": "switch", "title_id": HERE, "name": "Moss Garden"}]
    # changed from a console whose clock is ahead: what the person does next on the pages still counts
    body = {"schema": 1, "generation": read["generation"]}
    ahead = {**read["items"][0], "updated": ms(datetime.now(UTC) + timedelta(seconds=60))}
    ahead.pop("rev", None)
    assert console.patch("/api/lantern/v1/sync/wishes", json={**body, "items": [ahead]}).status_code == 200
    assert _post(lea, "/account/wishes/remove", key=f"switch/{HERE}").status_code == 303
    assert console.get("/api/lantern/v1/sync/wishes").json()["items"] == []
    assert "Add to my wishes" in _card(lea, HERE)


def test_the_synced_data_is_in_the_copy_and_goes_with_the_account(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _signed(app)
    _post(lea, "/account/game/wish", platform="switch", ids=GONE, id=GONE, wished="yes")
    with zipfile.ZipFile(io.BytesIO(lea.get("/account/export").content)) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".json"))
        synced = json.loads(archive.read(name))["synced"]
    assert [i["key"] for i in synced["wishes"]] == [f"switch/{GONE}"] and synced["installed"] == []
    app.state.accounts.delete_user("lea")
    assert wish_list.wishes(app.state.accounts.sync, "lea") == []


def test_a_file_of_a_newer_bridge_is_left_alone(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.close()
    path = tmp_path / "state" / wish_list.FILE
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 999")
    db.close()
    before = path.read_bytes()
    assert wish_list.open_sync(tmp_path / "state") is None and path.read_bytes() == before


def test_an_unread_store_takes_the_wishes_away_and_nothing_else(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / wish_list.FILE).write_bytes(b"not a database, whatever its name says" * 40)
    app = _bridge(tmp_path)
    lea = _signed(app)
    assert app.state.runtime.unusable == {"wishes": wish_list.FILE}
    card = _card(lea, GONE)
    assert "Ask for this game" in card and "Add to my wishes" not in card
    assert "This does not work for now." in lea.get("/account/wishes").text


def test_another_language_keeps_the_game(tmp_path: Path) -> None:
    lea = _signed(_bridge(tmp_path))
    page = lea.get(PAGE + GONE)
    target = f"/account/game?platform=switch&title_id={GONE}"
    assert page.text.count(f'name="next" value="{target.replace("&", "&amp;")}"') == 2
    same = {"origin": "https://bridge.example.org"}
    assert lea.post("/account/lang", data={"next": target, "lang": "fr"}, headers=same).headers["location"] == target
    assert "Demander ce jeu" in lea.get(target).text


def test_a_full_list_says_so(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _signed(app)
    sync = app.state.accounts.sync
    assert isinstance(sync, SqliteSync)
    sync.limit = 1
    fields = {"platform": "switch", "wished": "yes"}
    assert _post(lea, "/account/game/wish", ids=GONE, id=GONE, **fields).status_code == 303
    full = _post(lea, "/account/game/wish", ids=OTHER, id=OTHER, **fields)
    assert full.status_code == 413 and "Your wishes are full" in full.text
