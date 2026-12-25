# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The four places of a person's own pages, the shelf of games among them, and the one search box of the operators."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap

from lantern_bridge.config import AccountPages, FolderSource
from lantern_bridge.finding import MAX, plain, rank, words
from test_account_pages import _bridge, _signed
from test_roles import _team
from test_telemetry import QUEST, SHELF, SYSTEM, _full, _send

HERE = "0100ABCD00020000"
GAMES = "/account/games"


def _shelf(tmp_path: Path, **settings: Any) -> Any:
    """Three games: Moss Garden, Écume and Quest, which has an update."""
    more = tmp_path / "more"
    more.mkdir()
    (more / f"Quest [{QUEST}][v0].nsp").write_bytes(b"quest" * 100)
    (more / "Quest [0100ABCD00010800][v131072].nsp").write_bytes(b"later" * 100)
    (more / "Écume [0100ABCD00030000][v0].nsp").write_bytes(b"foam" * 900)
    app = _bridge(tmp_path, sources=[FolderSource("games", tmp_path / "games"), FolderSource("more", more)], **settings)
    app.state.runtime.cycle()
    return app


def _named(client: TestClient, query: str = "") -> list[str]:
    page = client.get(GAMES + query)
    assert page.status_code == 200, page.status_code
    return re.findall(r"<strong dir=\"auto\">([^<]+)</strong>", page.text)


def test_a_search_forgives_accents_capitals_and_the_order_of_the_words() -> None:
    assert plain("Réseau ÉTÉ") == "reseau ete" and words("  Moss   GARDEN ") == ["moss", "garden"]
    assert len("".join(words("a" * 5000))) == MAX
    assert rank("moss garden", ["garden", "moss"]) is not None and rank("moss garden", ["moss", "river"]) is None
    asked = ["moss"]
    order = [rank(name, asked) for name in ("moss", "moss garden", "old moss", "smossy")]
    assert order == sorted(order, key=lambda r: r if r is not None else 99) and len(set(order)) == 4
    assert rank("moss", []) is None


def test_every_place_opens_and_says_where_one_is(tmp_path: Path) -> None:
    lea = _signed(_shelf(tmp_path))
    home = lea.get("/account").text
    places = re.findall(r'href="(/account[a-z/]*)"', home.split("<nav", 1)[1].split("</nav>", 1)[0])
    assert places == ["/account", GAMES, "/account/messages", "/account/me"]
    for path in places:
        text = lea.get(path).text
        assert text.count("<h1") == 1 and f'<a href="{path}" aria-current="page"' in text, path
    mine = lea.get("/account/me").text
    for path in re.findall(r'href="(/account/[a-z-]+)"', mine):
        if path not in ("/account/export", *places):
            text = lea.get(path).text
            assert '<a href="/account/me" aria-current="true"' in text, path  # its place, and the way back
    assert 'href="/account/security"' in mine and 'action="/account/logout"' in mine


def test_the_library_is_browsed_searched_and_sorted(tmp_path: Path) -> None:
    lea = _signed(_shelf(tmp_path))
    assert _named(lea) == ["Écume", "Moss Garden", "Quest"]  # an accent does not go to the end
    assert _named(lea, "?q=ecume") == ["Écume"] and _named(lea, "?q=garden+moss") == ["Moss Garden"]
    assert _named(lea, "?sort=size")[0] == "Écume" and _named(lea, f"?q={HERE.lower()}") == ["Moss Garden"]
    assert set(_named(lea, "?only=new")) == {"Écume", "Moss Garden", "Quest"}
    nothing = lea.get(f"{GAMES}?q=%3Cscript%3Ezz").text
    assert "No game here matches." in nothing and "<script>zz" not in nothing
    assert _named(lea, "?sort=strange&only=strange&page=99") == ["Écume", "Moss Garden", "Quest"]


def test_what_is_on_the_consoles_and_late_is_told_from_what_they_share(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    lea = _signed(app)
    assert "only=mine" not in lea.get(GAMES).text  # nothing is known, so nothing is offered
    old = [{"title_id": QUEST, "app_id": QUEST, "type": "base", "version_code": 0}]
    assert _send(_full(app, name="Living room"), SHELF, system=SYSTEM, apps=old).status_code == 201
    assert _named(lea, "?only=mine") == ["Quest"] and _named(lea, "?only=updates") == ["Quest"]
    page = lea.get(f"/account/game?platform=switch&title_id={QUEST}").text
    assert "Living room" in page and "v131072" not in page  # a code of the system's says nothing to a person
    other = _signed(app, "zoe", "203.0.113.10")
    assert _named(other, "?only=mine") != ["Quest"] and "Living room" not in other.get(GAMES).text


@pytest.mark.parametrize("cap", [RatingCap(age=7, unrated="hide")])
def test_what_an_age_limit_hides_is_nowhere(tmp_path: Path, cap: RatingCap) -> None:
    app = _shelf(tmp_path)
    lea = _signed(app)
    app.state.accounts.update_user("lea", rating_cap=cap)
    for path in ("/account", GAMES, f"{GAMES}?q=moss", f"{GAMES}?only=new", f"{GAMES}?sort=new"):
        text = lea.get(path).text
        assert "Moss Garden" not in text and HERE not in text and "Quest" not in text, path
    strange, hidden = (lea.get(f"{GAMES}?q={q}").text.replace(q, "Q") for q in ("zzzz", "moss"))
    secret = re.compile(r"[0-9A-Za-z_-]{40,}")
    assert secret.sub("", strange) == secret.sub("", hidden)  # one that is hidden reads as one that is not there


def test_a_frozen_account_sees_no_library(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    lea = _signed(app)
    app.state.accounts.update_user("lea", state="suspended")
    assert "Moss Garden" not in lea.get("/account").text and "Moss Garden" not in lea.get(GAMES).text


def test_a_new_game_is_on_the_shelf_at_once(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    lea = _signed(app)
    assert "Kite" not in _named(lea)
    (tmp_path / "games" / "Kite [0100ABCD00040000][v0].nsp").write_bytes(b"kite" * 100)
    app.state.runtime.cycle()
    assert "Kite" in _named(lea)


def test_signed_out_the_places_ask_to_sign_in(tmp_path: Path) -> None:
    from test_account_pages import _browser

    stranger = _browser(_shelf(tmp_path, account_pages=AccountPages()))
    for path in (GAMES, "/account/me", f"/account/game/{HERE}/image/icon"):
        answer = stranger.get(path)
        assert answer.status_code in (303, 401, 403) and "Moss Garden" not in answer.text, path


# -- the operators' search box ---------------------------------------------------------------------------------------


def test_the_search_box_finds_only_what_the_role_may_open(tmp_path: Path) -> None:
    team = _team(tmp_path)
    team["owner"].app.state.accounts.create_user("telma", ())  # type: ignore[attr-defined]

    def groups(role: str, q: str) -> dict[str, list[str]]:
        answer = team[role].get("/admin/find", params={"q": q})
        assert answer.status_code == 200
        return {g["name"]: [line["label"] for line in g["lines"]] for g in answer.json()}

    assert groups("manager", "TELMA")["Accounts"] == ["telma"] and "Accounts" not in groups("observer", "telma")
    assert any("elemetry" in label for label in groups("admin", "telemetry")["Settings"])
    assert "Settings" not in groups("manager", "telemetry") and groups("owner", "   ") == {}


def test_a_group_shows_a_few_answers_and_leads_to_the_others(tmp_path: Path) -> None:
    owner = _team(tmp_path)["owner"]
    for n in range(9):
        owner.app.state.accounts.create_user(f"player{n}", ())  # type: ignore[attr-defined]
    (group,) = (g for g in owner.get("/admin/find?q=player").json() if g["icon"] == "accounts")
    assert len(group["lines"]) == 5 and group["total"] == 9 and group["more"] == "/admin/accounts?q=player"
    assert owner.get(group["more"]).status_code == 200
