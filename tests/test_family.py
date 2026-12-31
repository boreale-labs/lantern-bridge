# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The families: who looks after whose account, what a parent sees and does, and what stays closed to them."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.server.accounts import User, utc
from lantern.server.title_requests import StoredRequest

from lantern_bridge import people
from lantern_bridge.actions import Refused
from lantern_bridge.admin import i18n, presets, words
from lantern_bridge.family import FILE, MOST, SCHEMA, Family
from lantern_bridge.notices import ACCOUNT, Reader
from test_account_export import _taken
from test_account_pages import _bridge, _operator, _pair, _post, _signed

GAME = "0100ABCD00020000"
AT = "2026-12-01T00:00:00Z"


def _user(name: str, created: str = AT, state: str = "active") -> User:
    return User(name, created=created, state=state, scopes=())


LEA, TOM, ANA = (_user(name) for name in ("lea", "tom", "ana"))


# -- the file ---------------------------------------------------------------------------------------------


def test_nobody_looks_after_anybody_at_first_and_no_file_is_made(tmp_path: Path) -> None:
    family = Family(tmp_path)
    assert not family.any and family.care(LEA) is None and family.children(TOM) == () and family.locked is None
    family.forget("lea")
    family.settle([TOM])
    assert not (tmp_path / FILE).exists()


def test_who_looks_after_whom_is_kept(tmp_path: Path) -> None:
    family = Family(tmp_path)
    family.give(LEA, TOM)
    family.give(LEA, ANA)
    family.give(LEA, TOM)  # twice is once
    again = Family(tmp_path)
    care = again.care(LEA)
    assert care is not None and [name for name, _ in care.parents] == ["tom", "ana"]
    assert again.children(TOM) == (("lea", AT),) and again.looks_after(ANA, LEA) and not again.looks_after(LEA, ANA)
    assert again.take(LEA, "tom") and not again.take(LEA, "tom")
    assert again.take(LEA, "ana") and not again.any
    if os.name == "posix":
        assert (tmp_path / FILE).stat().st_mode & 0o777 == 0o600


def test_an_account_made_again_under_the_same_name_inherits_nothing(tmp_path: Path) -> None:
    family = Family(tmp_path)
    family.give(LEA, TOM)
    assert family.care(_user("lea", "2026-12-20T00:00:00Z")) is None
    assert family.children(_user("tom", "2026-12-20T00:00:00Z")) == ()


def test_what_another_program_wrote_is_read(tmp_path: Path) -> None:
    mine, other = Family(tmp_path), Family(tmp_path)
    other.give(LEA, TOM)
    assert mine.looks_after(TOM, LEA)


def test_what_is_not_known_is_kept(tmp_path: Path) -> None:
    row = {"account": "lea", "created": AT, "parents": [{"account": "tom", "created": AT}], "colour": "blue"}
    (tmp_path / FILE).write_text(json.dumps({"schema": SCHEMA, "children": [row, "?"], "later": [1]}), "utf-8")
    family = Family(tmp_path)
    family.give(LEA, ANA)
    kept = json.loads((tmp_path / FILE).read_text("utf-8"))
    assert kept["later"] == [1] and kept["children"][0]["colour"] == "blue" and len(kept["children"][0]["parents"]) == 2


@pytest.mark.parametrize("text", ['{"schema": 2, "children": []}', "{", "[]", '{"schema": 1, "children": 3}'])
def test_a_newer_or_broken_file_is_left_as_it_is(tmp_path: Path, text: str) -> None:
    (tmp_path / FILE).write_text(text, "utf-8")
    family = Family(tmp_path)
    assert family.locked and not family.any
    with pytest.raises(OSError):
        family.give(LEA, TOM)
    family.forget("lea")
    family.settle([])
    assert (tmp_path / FILE).read_text("utf-8") == text


def test_a_pause_is_known_only_while_the_account_is_frozen(tmp_path: Path) -> None:
    family = Family(tmp_path)
    family.give(LEA, TOM)
    family.pause(LEA, "tom")
    frozen = _user("lea", state="frozen")
    assert family.paused_by(frozen) == "tom" and family.paused_by(LEA) == ""
    family.settled(["lea"])
    assert family.paused_by(frozen) == ""


def test_a_word_is_kept_while_its_request_waits(tmp_path: Path) -> None:
    family = Family(tmp_path)
    family.give(LEA, TOM)
    family.agree(LEA, "r1", "tom", ["r1", "r2"])
    family.agree(LEA, "r9", "tom", ["r1", "r2"])  # not one of hers
    assert family.agreed() == {"r1": "tom"}
    family.agree(LEA, "r2", "tom", ["r2"])
    assert family.agreed() == {"r2": "tom"}


def test_a_deleted_account_leaves_every_family(tmp_path: Path) -> None:
    family = Family(tmp_path)
    family.give(LEA, TOM)
    family.give(LEA, ANA)
    family.forget("tom")
    assert "tom" not in (tmp_path / FILE).read_text("utf-8") and family.looks_after(ANA, LEA)
    family.settle([LEA])  # ana went while the bridge was off
    assert not family.any and "ana" not in (tmp_path / FILE).read_text("utf-8")


# -- a bridge with a family -------------------------------------------------------------------------------


def _family(tmp_path: Path) -> Any:
    """lea looks after kid; zoe is somebody else."""
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    accounts.create_user("kid", presets.PRESETS["full"])
    people.look_after(app.state.runtime, accounts.user("kid"), accounts.user("lea"), role="admin")
    return app


def _asks(app: Any, ident: str = "r1", title: str = "0100DDDD00010000", name: str = "Gale") -> None:
    app.state.runtime.asks.add(StoredRequest(ident, "kid", "switch", title, "open", utc(), name=name))


def _request(app: Any, ident: str) -> StoredRequest:
    found: StoredRequest = next(r for r in app.state.runtime.asks.requests() if r.id == ident)
    return found


def _kid(app: Any) -> User:
    user: User = app.state.accounts.user("kid")
    return user


def _does(browser: TestClient, deed: str, **fields: str) -> Any:
    return _post(browser, f"/account/family/kid/{deed}", "/account/me", **fields)


def test_only_who_looks_after_a_child_opens_its_page(tmp_path: Path) -> None:
    app = _family(tmp_path)
    lea, zoe, kid = _signed(app), _signed(app, "zoe"), _signed(app, "kid")
    assert "kid" in lea.get("/account/family").text and lea.get("/account/family/kid").status_code == 200
    for other in (zoe, kid):
        assert other.get("/account/family/kid").status_code == 404
        assert "/account/family" not in other.get("/account/me").text
        for deed in ("limit", "pause", "answer"):
            assert _does(other, deed, age="18", pause="on", id="r1").status_code == 404
    assert lea.get("/account/family/zoe").status_code == lea.get("/account/family/nobody").status_code == 404
    assert _does(lea, "delete").status_code == 404
    people.stop_looking_after(app.state.runtime, _kid(app), "lea", role="admin")
    assert lea.get("/account/family/kid").status_code == 404  # at once, with a link kept from before
    assert _kid(app).state == "active" and _kid(app).rating_cap is None


def test_no_deed_without_the_word_of_the_page(tmp_path: Path) -> None:
    app = _family(tmp_path)
    lea = _signed(app)
    assert lea.post("/account/family/kid/pause", data={"pause": "on"}).status_code in (400, 403)
    assert _kid(app).state == "active"


def test_a_parent_sets_the_age_limit_within_their_own(tmp_path: Path) -> None:
    app = _family(tmp_path)
    lea = _signed(app)
    assert _does(lea, "limit", age="7", hide_unrated="on").status_code == 303
    assert _kid(app).rating_cap == RatingCap(age=7, unrated="hide")
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=12, unrated="hide"))
    assert _does(lea, "limit", age="18").status_code == 303
    cap = _kid(app).rating_cap
    assert cap is not None and (cap.age, cap.unrated) == (12, "hide")
    for wrong in ("", "abc", "0"):
        refused = _does(lea, "limit", age=wrong)
        assert refused.status_code == 400 and "An age is a number from 1 to 99." in refused.text
    assert _kid(app).rating_cap == cap


def test_a_parent_pauses_and_resumes_but_never_lifts_an_operators_freeze(tmp_path: Path) -> None:
    app = _family(tmp_path)
    lea, runtime = _signed(app), app.state.runtime
    token = _pair(app, "kid", "Kids' room", ("library",))
    console = TestClient(
        app, base_url="https://testserver", client=("203.0.113.50", 1), headers={"authorization": f"Bearer {token}"}
    )
    assert _does(lea, "pause", pause="on").status_code == 303
    assert _kid(app).state == "frozen" and runtime.family.paused_by(_kid(app)) == "lea"
    assert console.get("/api/lantern/v1/titles").status_code in (401, 403)
    assert "Lift the pause" in lea.get("/account/family/kid").text
    assert _does(lea, "pause", pause="off").status_code == 303 and _kid(app).state == "active"
    # paused by lea, then frozen by an operator: only an operator thaws it from now on
    _does(lea, "pause", pause="on")
    assert people.set_accounts_state(app.state.admin_pages.lantern, runtime, ["kid"], "frozen", actor="boss") == ["kid"]
    page = lea.get("/account/family/kid").text
    assert "Lift the pause" not in page and "only they can thaw it" in page
    assert _does(lea, "pause", pause="off").status_code == 409 and _kid(app).state == "frozen"
    people.set_accounts_state(app.state.admin_pages.lantern, runtime, ["kid"], "active", actor="boss")
    assert _kid(app).state == "active" and "paused_by" not in (tmp_path / "state" / FILE).read_text("utf-8")


def test_a_paused_child_reads_who_paused_it(tmp_path: Path) -> None:
    app = _family(tmp_path)
    lea, kid = _signed(app), _signed(app, "kid")
    _does(lea, "pause", pause="on")
    assert "lea paused this account" in kid.get("/account").text


def test_a_parent_agrees_and_the_operator_reads_it(tmp_path: Path) -> None:
    app = _family(tmp_path)
    _asks(app)
    lea, boss = _signed(app), _operator(app)
    assert "kid asks for 1 game." in lea.get("/account").text
    assert "Gale" in lea.get("/account/family/kid").text
    assert _does(lea, "answer", id="r1", answer="yes").status_code == 303
    assert _request(app, "r1").status == "open"  # the operator decides
    assert "lea agreed, as the family." in boss.get("/admin/requests").text
    assert "lea agreed" in lea.get("/account/family/kid").text
    assert _does(lea, "answer", id="nothing", answer="yes").status_code == 303
    assert app.state.runtime.family.agreed() == {"r1": "lea"}


def test_a_parent_declines_with_a_word(tmp_path: Path) -> None:
    app = _family(tmp_path)
    _asks(app)
    _does(_signed(app), "answer", id="r1", answer="no", reason="  After  the holidays ")
    kept = _request(app, "r1")
    assert (kept.status, kept.reason) == ("declined", "After the holidays")
    assert "After the holidays" in _signed(app, "kid").get("/account/requests").text


def test_a_parent_answers_only_for_their_child(tmp_path: Path) -> None:
    app = _family(tmp_path)
    app.state.runtime.asks.add(StoredRequest("z1", "zoe", "switch", "0100DDDD00010000", "open", utc(), name="Gale"))
    _does(_signed(app), "answer", id="z1", answer="no")
    assert _request(app, "z1").status == "open"


def test_a_parent_is_told_of_a_game_their_child_asks_for(tmp_path: Path) -> None:
    app = _family(tmp_path)
    app.state.admin_pages.events.looks_after(app.state.accounts.user("lea"))
    _asks(app)
    app.state.admin_pages.events.asked("kid", None)
    lea = app.state.accounts.user("lea")
    told = app.state.notices.store.lines(Reader(ACCOUNT, lea.name, lea.created))
    assert [line.subject for line in told] == ["child_asked"]


def test_the_child_reads_who_looks_after_it_and_what_they_read(tmp_path: Path) -> None:
    app = _family(tmp_path)
    people.change_account(app.state.accounts, app.state.runtime, _kid(app), rating_cap=RatingCap(age=10), role="admin")
    kid = _signed(app, "kid")
    assert "Looks after this account: lea." in kid.get("/account").text
    assert "up to age 10" in kid.get("/account/games").text
    assert "ask lea, or the person who runs the server" in kid.get("/account/me").text
    page = kid.get("/account/privacy").text
    assert "Who looks after it" in page and "The latest ones, with the games" in page
    alone = _signed(app, "zoe").get("/account/privacy").text
    assert "Who looks after it" not in alone and "Who runs the server" in alone


# -- what an operator names -------------------------------------------------------------------------------


def test_an_operator_names_a_parent_and_takes_them_away(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("kid", presets.PRESETS["full"])
    boss = _operator(app)
    page = "/admin/accounts/kid/access"
    assert "Add lea" in boss.get(f"{page}?parent=LE").text
    done = _post(boss, "/admin/accounts/kid/family", page, person="lea")
    assert done.status_code == 303 and done.headers["location"].endswith("#family")
    assert (
        "Remove lea" in boss.get(page).text
        and "Looks after these accounts" in boss.get("/admin/accounts/lea/access").text
    )
    assert _post(boss, "/admin/accounts/kid/family", page, person="nobody").status_code == 404
    assert _post(boss, "/admin/accounts/kid/family", page, person="lea", deed="drop").status_code == 303
    assert not app.state.runtime.family.any
    said = [(e.subject, e.detail) for e in app.state.runtime.history.events() if e.kind == "account_changed"]
    assert ("kid", "looked after by: lea") in said


def test_every_tab_of_an_account_says_who_looks_after_it(tmp_path: Path) -> None:
    app = _family(tmp_path)
    boss = _operator(app)
    tabs = ("/admin/accounts/{}", "/admin/messages/with/{}", "/admin/accounts/{}/requests", "/admin/accounts/{}/access")
    for tab in tabs:
        assert "looked after by lea" in boss.get(tab.format("kid")).text, tab
        assert "looked after by" not in boss.get(tab.format("zoe")).text, tab


def test_who_may_not_be_looked_after_or_look_after(tmp_path: Path) -> None:
    app = _family(tmp_path)
    runtime, accounts = app.state.runtime, app.state.accounts
    lea, zoe, kid = accounts.user("lea"), accounts.user("zoe"), _kid(app)

    def refused(child: User, parent: User, role: str = "admin") -> str:
        with pytest.raises(Refused) as why:
            people.look_after(runtime, child, parent, role=role)
        return str(why.value.code)

    assert refused(kid, kid) == "family"
    assert refused(lea, zoe) == "family"  # lea looks after somebody
    assert refused(zoe, kid) == "family"  # somebody looks after kid
    accounts.create_user("chief", ("library", "admin"))
    assert refused(accounts.user("chief"), zoe, "manager") == "protected"
    assert refused(accounts.user("chief"), zoe) in ("family", "protected")
    for number in range(MOST - 1):
        accounts.create_user(f"p{number}", ("library",))
        people.look_after(runtime, kid, accounts.user(f"p{number}"), role="admin")
    assert refused(kid, zoe) == "family"


def test_a_child_given_the_rights_of_an_administrator_closes_to_its_parent(tmp_path: Path) -> None:
    app = _family(tmp_path)
    lea = _signed(app)
    app.state.accounts.update_user("kid", scopes=("library", "admin"))
    assert lea.get("/account/family/kid").status_code == 404
    assert _does(lea, "pause", pause="on").status_code == 404


# -- what is kept of it -----------------------------------------------------------------------------------


def test_the_copy_of_an_account_says_it_and_a_deletion_takes_it_all(tmp_path: Path) -> None:
    app = _family(tmp_path)
    accounts = app.state.accounts
    of_kid, _, _ = _taken(_signed(app, "kid"))
    of_lea, _, _ = _taken(_signed(app))
    assert of_kid["account"]["looked_after_by"] == ["lea"] and "looks_after" not in of_kid["account"]
    assert of_lea["account"]["looks_after"] == ["kid"] and "looked_after_by" not in of_lea["account"]
    accounts.delete_user("lea")
    assert "lea" not in (tmp_path / "state" / FILE).read_text("utf-8")
    assert app.state.runtime.family.care(_kid(app)) is None


# -- the genres -------------------------------------------------------------------------------------------


def test_every_genre_is_said_in_every_language() -> None:
    for code in i18n.LANGUAGES:
        tr = i18n.translator(code)
        said = [tr(text) for text in words.GENRES.values()]
        assert all(said) and len(set(said)) == len(said), code
    assert i18n.translator("fr")("Role-playing") == "Jeu de rôle"
