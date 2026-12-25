# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games a person sends to their own consoles, with a made-up console that comes for them over HTTP as a Lantern
app does (spec § 23): what may be sent and where, what the page says of it, and what is left once it is over."""

from __future__ import annotations

import dataclasses
import io
import json
import re
import sqlite3
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.server.pickups import StoredConsole, StoredPickup, new_pickup_id
from lantern.server.sqlite_pickups import SCHEMA, SqlitePickups
from lantern.sync import ms

from lantern_bridge import pickups
from lantern_bridge.account import sends
from lantern_bridge.app import make_app
from lantern_bridge.config import ConfigError, PickupsPlan, parse_pickups
from lantern_bridge.notice_events import reader_of
from test_account_pages import _bridge as _empty
from test_account_pages import _console, _operator, _pair, _post, _signed

GAME = "0100ABCD00020000"
PAGE = f"/account/game?platform=switch&title_id={GAME}"
V1 = "/api/lantern/v1/pickups"
SWITCH = {"lantern-platform": "switch"}


def _bridge(tmp_path: Path) -> Any:
    """Its library is read, and has the game."""
    app = _empty(tmp_path)
    app.state.runtime.cycle()
    return app


class Console:
    """A console of this person whose app takes the games sent to it."""

    def __init__(self, app: Any, name: str, accept: str | None = "ask", user: str = "lea") -> None:
        self.http: TestClient = _console(app, _pair(app, user, name, ("library", "sync.read", "sync.write", "pickups")))
        self.id = next(d.id for d in app.state.accounts.devices(user) if d.device == name)
        if accept is not None:
            self.accepts(accept)

    def accepts(self, accept: str) -> None:
        said = self.http.put(f"{V1}/consoles/current", json={"schema": 1, "accept": accept}, headers=SWITCH)
        assert said.status_code == 200, said.text

    def waiting(self) -> list[dict[str, Any]]:
        return list(self.http.get(f"{V1}?console=current&state=open").json()["items"])

    def says(self, state: str, reason: str | None = None) -> None:
        """Of the first game that waits."""
        body = {"schema": 1, "state": state, **({"reason": reason} if reason else {})}
        said = self.http.put(f"{V1}/{self.waiting()[0]['id']}/state", json=body)
        assert said.status_code == 200, said.text

    def has(self, title_id: str) -> None:
        """It syncs that this game is installed there."""
        value = {"device": "x", "platform": "switch", "apps": [{"app_id": title_id, "version_code": 0}]}
        generation = self.http.get("/api/lantern/v1/sync/installed").json()["generation"]
        item = {"key": self.id, "updated": ms(datetime.now(UTC)), "value": value}
        body = {"schema": 1, "generation": generation, "items": [item]}
        said = self.http.patch("/api/lantern/v1/sync/installed", json=body)
        assert said.status_code == 200, said.text


def _draw(browser: TestClient, page: str = PAGE) -> str:
    found = re.search(r'name="draw" value="([^"]+)"', browser.get(page).text)
    assert found is not None
    return found.group(1)


def _send(browser: TestClient, *consoles: Console, **more: str) -> Any:
    fields = {"platform": "switch", "ids": GAME, "id": GAME, "draw": more.pop("draw", "") or _draw(browser), **more}
    return _post(browser, "/account/game/send", PAGE, **fields, **{f"to.{c.id}": "1" for c in consoles})


def _sent(browser: TestClient) -> str:
    return str(browser.get("/account/sent").text)


def _press(browser: TestClient, deed: str, **fields: str) -> Any:
    return _post(browser, f"/account/sent/{deed}", "/account/me", **fields)


def _ids(app: Any, user: str = "lea") -> list[str]:
    return [p.id for p in app.state.accounts.pickups.pickups(user)]


# -- from the page to the console --------------------------------------------------------------------------------------


def test_a_game_goes_to_the_console_and_the_page_says_how_far_it_went(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, console = _signed(app), Console(app, "Living room")
    assert "pickup_days" in console.http.get("/.well-known/lantern").text
    page = browser.get(PAGE).text
    assert "Send to Living room" in page and "It asks you there" in page
    done = _send(browser, console)
    assert done.status_code == 303 and done.headers["location"].startswith("/account/sent?m=game_sent#")
    (left,) = console.waiting()
    assert (left["title_id"], left["state"], left["console"]) == (GAME, "waiting", console.id)
    assert "lea" not in json.dumps(left)  # nothing says who sent it
    assert "Waits for the console" in _sent(browser)
    assert "Already on its way" in browser.get(PAGE).text
    for state, words in (
        ("seen", "Shown on the console"),
        ("queued", "Accepted: the console downloads it"),
        ("installed", "Installed"),
    ):
        console.says(state)
        assert words in browser.get("/account/sent?fragment=list").text
    assert not console.waiting()


def test_a_refusal_and_a_failure_are_said_and_can_be_sent_again(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, one, two = _signed(app), Console(app, "Living room"), Console(app, "Travel Lite")
    assert _send(browser, one, two).status_code == 303
    one.says("declined")
    two.says("failed", "space")
    page = _sent(browser)
    assert "Declined on the console" in page and "There is no room left on the console." in page
    first, second = (
        next(p.id for p in app.state.accounts.pickups.pickups("lea") if p.console == c.id) for c in (one, two)
    )
    assert _press(browser, "again", id=first).status_code == 303
    assert len(one.waiting()) == 1 and not two.waiting()
    assert first not in _ids(app) and second in _ids(app)  # the new one takes the place of the old one
    assert "Declined on the console" not in _sent(browser)
    one.accepts("none")
    two.accepts("none")
    refused = _press(browser, "again", id=second)
    assert refused.status_code == 409 and "This console takes no game for now." in refused.text


@pytest.mark.parametrize("reason", sorted(sends.REASONS))
def test_every_reason_of_a_failure_has_its_words(tmp_path: Path, reason: str) -> None:
    app = _bridge(tmp_path)
    browser, console = _signed(app), Console(app, "Living room")
    _send(browser, console)
    console.says("failed", reason)
    assert sends.REASONS[reason] in _sent(browser)


def test_what_waits_is_cancelled_and_what_is_over_is_removed(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, one, two = _signed(app), Console(app, "Living room"), Console(app, "Travel Lite")
    _send(browser, one, two)
    first = one.waiting()[0]["id"]
    done = _press(browser, "withdraw", id=first, open="yes")
    assert "m=send_cancelled" in done.headers["location"] and not one.waiting() and two.waiting()
    # the console was quicker: what it says stays on the page
    two.says("installed")
    late = _press(browser, "withdraw", id=_ids(app)[0], open="yes")
    assert late.status_code == 409 and "Too late" in late.text and len(_ids(app)) == 1
    _send(browser, one)
    assert "m=sends_cleared" in _press(browser, "withdraw", over="1").headers["location"]
    assert len(_ids(app)) == 1 and one.waiting()
    assert "m=sends_cancelled" in _press(browser, "withdraw", game=f"switch/{GAME}").headers["location"]
    assert not _ids(app) and "You sent no game yet." in _sent(browser)


def test_the_same_form_sent_twice_sends_the_game_once(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, console = _signed(app), Console(app, "Living room")
    draw = _draw(browser)
    for _ in range(2):
        assert _send(browser, console, draw=draw).status_code == 303
    assert len(console.waiting()) == 1
    # another form for the same console: it says so and leaves nothing
    assert _send(browser, console, draw="b" * 24).status_code == 409
    assert len(console.waiting()) == 1


# -- to one's own consoles, and no further than an age limit -----------------------------------------------------------


def test_a_person_sends_to_their_own_consoles_only(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("mia", ("library", "account", "pickups"))
    browser, other = _signed(app), Console(app, "Kids room", user="mia")
    Console(app, "Living room")
    assert "Kids room" not in browser.get(PAGE).text
    assert _send(browser, other).status_code == 409 and not other.waiting()
    mia = _signed(app, "mia")
    assert _send(mia, other).status_code == 303
    (ident,) = _ids(app, "mia")
    for deed in ("withdraw", "again"):
        _press(browser, deed, id=ident, open="yes")
    assert len(other.waiting()) == 1 and "Kids room" not in _sent(browser)


def test_an_age_limit_holds_for_the_account_and_for_each_console(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    browser, one, two = _signed(app), Console(app, "Living room"), Console(app, "Kids room")
    accounts.update_device(two.id, rating_cap=RatingCap(age=10, unrated="hide"))
    assert "Its age limit hides this game" in browser.get(PAGE).text
    assert _send(browser, two).status_code == 409
    assert _send(browser, one, two).headers["location"].startswith("/account/sent?m=game_sent_some")
    assert one.waiting() and not two.waiting()
    accounts.update_user("lea", rating_cap=RatingCap(age=10, unrated="hide"))
    assert 'name="draw"' not in browser.get(PAGE).text and "Moss Garden" not in _sent(browser)
    fields = {"platform": "switch", "ids": GAME, "id": GAME, "draw": "a" * 24, f"to.{one.id}": "1"}
    assert _post(browser, "/account/game/send", PAGE, **fields).status_code == 403


def test_a_console_that_cannot_take_it_says_why(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    assert "Pair a console to send games" in browser.get(PAGE).text
    old = Console(app, "Old one", None)
    assert "once its app takes them" in browser.get(PAGE).text
    closed, held, kept = Console(app, "Closed", "none"), Console(app, "Held back"), Console(app, "Has it")
    app.state.accounts.update_device(held.id, suspended=True)
    kept.has(GAME)
    page = browser.get(PAGE).text
    for why in ("none", "suspended", "here"):
        assert sends.WHY[why] in page
    assert "1 device is not listed" in page and "Old one" not in page
    assert _send(browser, old, closed, held, kept).status_code == 409
    assert _send(browser, all="1").status_code == 409
    assert _send(browser).status_code == 400
    assert not _ids(app)


def test_only_one_of_our_own_forms_sends_something(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, console = _signed(app), Console(app, "Living room")
    fields = {"platform": "switch", "ids": GAME, "id": GAME, "draw": "a" * 24, f"to.{console.id}": "1"}
    assert browser.post("/account/game/send", data=fields).status_code == 403
    assert _post(browser, "/account/game/send", PAGE, **{**fields, "draw": "short"}).status_code == 403
    assert _post(browser, "/account/game/send", PAGE, **{**fields, "id": "0100ABCD00090000"}).status_code == 403
    assert browser.get("/account/game/send").status_code == 405
    for path in ("withdraw", "again"):
        assert browser.post(f"/account/sent/{path}", data={"id": "x"}).status_code == 403
    assert not console.waiting()


def test_who_may_not_send_sees_nothing_of_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    guest = _signed(app, "zoe")
    for path in (PAGE, "/account/wishes", "/account/sent"):
        assert 'href="/account/sent"' not in guest.get(path).text
    assert "You cannot send games" in _sent(guest) and 'name="draw"' not in guest.get(PAGE).text
    browser, console = _signed(app), Console(app, "Living room")
    _send(browser, console)
    app.state.accounts.update_user("lea", state="frozen")
    assert "Your account is frozen" in _sent(browser) and 'name="draw"' not in browser.get(PAGE).text
    assert _press(browser, "withdraw", id=_ids(app)[0], open="yes").status_code == 403


# -- many consoles -----------------------------------------------------------------------------------------------------


def _many(app: Any, count: int) -> list[str]:
    accounts, scopes = app.state.accounts, ("library", "pickups")
    for n in range(count):
        accounts.issue("lea", f"Console {n:04d}", scopes)
    ids = [d.id for d in accounts.devices("lea")]
    for ident in ids:
        accounts.pickups.set_console("lea", StoredConsole(ident, "switch", "ask"))
    return ids


def test_a_thousand_consoles_take_a_game_at_once(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    _many(app, 1000)
    started = time.monotonic()
    page = browser.get(PAGE).text
    assert page.count('type="checkbox"') == sends.CONSOLES and "988 more consoles" in page
    assert "Send to my 1000 consoles" in page or "Send to my 1,000 consoles" in page
    found = browser.get(f"{PAGE}&to={GAME}&console=console+001").text
    assert "Send to the 10 consoles found" in found and '<details class="chooser" open>' in found
    assert _send(browser, all="1", console="console 001").status_code == 303 and len(_ids(app)) == 10
    assert _send(browser, all="1").status_code == 303 and len(_ids(app)) == 1000
    page = _sent(browser)
    assert len(page) < 100_000 and "See the 1000 consoles" in page.replace("1,000", "1000")
    one = browser.get(f"/account/sent?game=switch%2F{GAME}&p=2").text
    assert one.count('class="voyage') == sends.ROWS and "2 / 10" in one
    assert _press(browser, "withdraw", game=f"switch/{GAME}").status_code == 303 and not _ids(app)
    assert time.monotonic() - started < 60


def test_the_page_shows_the_games_a_part_at_a_time_and_by_what_became_of_them(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, (ident, *_) = _signed(app), _many(app, 2)
    now = datetime.now(UTC)
    states = ("waiting", "installed", "declined")
    store = app.state.accounts.pickups
    for n in range(45):
        at = (now - timedelta(minutes=50 - n)).strftime("%Y-%m-%dT%H:%M:%SZ")
        title = f"0100ABCD{n + 16:04X}0000"
        store.leave(
            [StoredPickup(new_pickup_id(), "lea", "switch", title, ident, states[n % 3], at, at, f"Game {n}")], None
        )
    first = _sent(browser)
    assert "Game 44<" in first and "Game 24<" not in first and "1 / 3" in first
    assert "Game 0<" in browser.get("/account/sent?p=99").text
    done = browser.get("/account/sent?show=done").text
    assert "Game 43<" in done and "Game 44<" not in done and done.count('class="voyage ok"') == 15
    assert browser.get("/account/sent?show=%3Cb%3E&p=x&game=nothing").status_code == 200


# -- what is told and kept ---------------------------------------------------------------------------------------------


def test_a_person_is_told_once_nothing_more_comes_of_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, console = _signed(app), Console(app, "Living room")
    who = reader_of(app.state.accounts.user("lea"))
    app.state.notices.set(who, "sent_game", "app", True)
    _send(browser, console)
    console.says("seen")
    assert not app.state.notices.store.unseen(who)
    console.says("installed")
    assert app.state.notices.store.unseen(who) == 1
    assert "Moss Garden" in browser.get("/account/notifications").text


def test_the_copy_holds_them_and_an_account_deleted_leaves_none(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, console = _signed(app), Console(app, "Living room")
    _send(browser, console)
    with zipfile.ZipFile(io.BytesIO(browser.get("/account/export").content)) as archive:
        name = next(n for n in archive.namelist() if n.endswith("account.json"))
        held = json.loads(archive.read(name))["sent_games"]
    assert held["consoles"] == [{"id": console.id, "platform": "switch", "accept": "ask"}]
    assert [g["title_id"] for g in held["games"]] == [GAME]
    app.state.accounts.delete_user("lea")
    assert not app.state.accounts.pickups.users()


def test_a_console_signed_out_takes_what_waited_for_it_away(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, console = _signed(app), Console(app, "Living room")
    _send(browser, console)
    assert _post(browser, f"/account/devices/{console.id}/signout").status_code == 303
    assert "Living room" not in _sent(browser) and not _ids(app)


def test_the_operators_have_a_switch_and_no_view(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, console, boss = _signed(app), Console(app, "Living room"), _operator(app)
    _send(browser, console)
    page = boss.get("/admin/config/pickups").text
    assert 'name="pickups"' in page and "no page of the administration shows it" in page
    assert "Moss Garden" not in boss.get("/admin/accounts/lea").text
    config = dataclasses.replace(app.state.runtime.config, pickups=PickupsPlan(enabled=False))
    app = make_app(config, tmp_path / "state", run=False)
    app.state.runtime.cycle()
    browser = _signed(app)
    assert 'name="draw"' not in browser.get(PAGE).text
    assert 'href="/account/sent"' not in browser.get("/account/wishes").text
    assert (
        "pickup_days"
        not in _console(app, _pair(app, "lea", "New one", ("library", "pickups"))).get("/.well-known/lantern").text
    )
    assert len(_ids(app)) == 1  # kept until it is turned on again


# -- the file and the setting ------------------------------------------------------------------------------------------


def test_the_setting_is_read_strictly_and_keeps_what_it_does_not_know() -> None:
    assert parse_pickups(None) == PickupsPlan() and PickupsPlan().enabled
    assert parse_pickups({"enabled": False, "later": 1}).table() == {"enabled": False, "later": 1}
    refused: tuple[Any, ...] = ([], {"enabled": "yes"})
    for wrong in refused:
        with pytest.raises(ConfigError):
            parse_pickups(wrong)


def test_a_file_of_a_newer_version_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / pickups.FILE
    SqlitePickups(path).close()
    with sqlite3.connect(path) as db:
        db.execute(f"PRAGMA user_version = {SCHEMA + 1}")
    db.close()
    before = path.read_bytes()
    assert pickups.open_pickups(tmp_path) is None and path.read_bytes() == before


def test_the_accounts_of_before_get_the_right_once(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    accounts.pickups.close()
    (tmp_path / "state" / pickups.FILE).unlink()
    accounts.update_user("lea", scopes=("library", "account"))
    store = pickups.open_pickups(tmp_path / "state", accounts)
    assert store is not None and "pickups" in accounts.user("lea").scopes
    assert "pickups" not in accounts.user("zoe").scopes  # a guest
    store.close()
    accounts.update_user("lea", scopes=("library", "account"))  # taken back by an operator: it stays so
    pickups.open_pickups(tmp_path / "state", accounts).close()  # type: ignore[union-attr]
    assert "pickups" not in accounts.user("lea").scopes
