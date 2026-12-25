# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The list of games a person sends a web site (Lantern spec § 24.2): which sites, who, what, and what opening the page
does not do."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from lantern.models import RatingCap

from lantern_bridge import links
from lantern_bridge.config import ATLAS_SITE, Config, ConfigError, SitesPlan, load, parse_sites
from test_account_pages import WORD, _bridge, _browser, _operator, _signed
from test_admin import _csrf

GAME, STATE = "0100ABCD00020000", "n5Yw0Kq2Zr8Tb1Lx7cVd3f"
SITE = "https://games.example.org"
ON = SitesPlan(True, (SITE,))
ASKED = {"platform": "switch", "origin": SITE, "state": STATE}
QUERY = f"platform=switch&origin=https%3A%2F%2Fgames.example.org&state={STATE}"
LINK, PAGE = f"/.well-known/lantern-share?{QUERY}", f"/account/share?{QUERY}"
HTML = {"accept": "text/html"}


def _guarded(answer: Any) -> None:
    said = answer.headers
    assert "frame-ancestors 'none'" in said["content-security-policy"] and said["cache-control"] == "no-store"
    assert said["referrer-policy"] == "same-origin" and "access-control-allow-origin" not in said
    # the window has to keep its link to the page that opened it (L-24.2-7)
    assert "cross-origin-opener-policy" not in said


def _send(client: Any, **fields: str) -> Any:
    csrf = _csrf(client.get("/account/me").text)
    return client.post("/account/share", data={"csrf": csrf, **ASKED, **fields})


def test_nobody_shares_until_the_operator_says_so_but_where_the_library_is_open(tmp_path: Path) -> None:
    config = Config(uid="x", name="Shelf")
    assert not config.shares_lists and config.sites.origins == (ATLAS_SITE,)
    assert not links.shares(config, ATLAS_SITE) and links.pages(config) == ("title",)
    config.public = True
    assert links.shares(config, ATLAS_SITE) and links.pages(config) == ("title", "share")
    config.sites = SitesPlan(False)
    assert not config.shares_lists  # a choice wins over both
    app = _bridge(tmp_path)
    assert _browser(app).get("/.well-known/lantern").json()["pages"] == ["title"]
    refused = _signed(app).get(LINK, headers=HTML)
    assert refused.status_code == 403 and "Not shared with this site" in refused.text
    _guarded(refused)


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"enabled": 1},
        {"origins": SITE},
        {"origins": [SITE + "/"]},
        {"origins": ["*"]},
        {"origins": [3]},
        {"origins": [f"https://g{n}.example.org" for n in range(21)]},
    ],
)
def test_a_wrong_table_is_refused(raw: Any) -> None:
    with pytest.raises(ConfigError, match="sites"):
        parse_sites(raw)


def test_what_a_newer_version_wrote_is_kept() -> None:
    raw = {"origins": [SITE, SITE], "more": 1}
    assert parse_sites(raw).table() == {"origins": [SITE], "more": 1}


def test_the_page_names_the_site_and_opening_it_sends_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    app.state.runtime.cycle()
    assert lea.get("/.well-known/lantern").json()["pages"] == ["title", "share"]
    onward = lea.get(LINK, headers=HTML)
    assert onward.status_code == 200 and "set-cookie" not in onward.headers
    assert f"0;url=/account/share?{QUERY.replace('&', '&amp;')}" in onward.text
    page = lea.get(PAGE)
    assert page.status_code == 200 and "games.example.org</strong>" in page.text
    assert "data-send data-wait" in page.text and "the number of 1 game," in page.text
    assert GAME not in page.text and "Moss Garden" not in page.text
    for answer in (onward, page):
        _guarded(answer)


def test_the_message_holds_the_games_and_nothing_else(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    app.state.runtime.cycle()
    said = _send(lea)
    _guarded(said)
    assert said.json() == {
        "schema": 1,
        "lantern": "titles",
        "state": STATE,
        "platform": "switch",
        "title_ids": [GAME],
        "complete": True,
    }


def test_a_hidden_game_is_left_out_and_not_told(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    empty = lea.get(PAGE).text
    assert "There is no game to share." in empty and "data-send" not in empty
    app.state.runtime.cycle()
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=7, unrated="hide"))
    assert _send(lea).json()["title_ids"] == []
    hidden = lea.get(PAGE).text
    assert hidden[hidden.index("<main") :] == empty[empty.index("<main") :]


@pytest.mark.parametrize("change", [{"state": "frozen"}, {"scopes": ("requests",)}])
def test_an_account_that_does_not_see_the_library_has_nothing_to_send(tmp_path: Path, change: dict[str, Any]) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    app.state.runtime.cycle()
    app.state.accounts.update_user("lea", **change)
    assert "There is no game to share." in lea.get(PAGE).text and _send(lea).json()["title_ids"] == []


def test_another_platform_has_no_game_here(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    app.state.runtime.cycle()
    assert "There is no game to share." in lea.get(PAGE.replace("=switch", "=android")).text


def test_only_the_sites_of_the_list_and_only_from_our_own_page(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    app.state.runtime.cycle()
    for other in ("https://games.example.org:8443", "https://evil.example.org"):
        query = QUERY.replace("https%3A%2F%2Fgames.example.org", other)
        for path in (f"/.well-known/lantern-share?{query}", f"/account/share?{query}"):
            answer = lea.get(path, headers=HTML)
            assert answer.status_code == 403 and "evil" not in answer.text and "data-send" not in answer.text
        assert _send(lea, origin=other).status_code == 403
    for wrong in ({"origin": "*"}, {"state": "short"}, {"platform": "web"}):
        assert _send(lea, **wrong).status_code == 403
    assert lea.post("/account/share", data=ASKED).status_code == 403  # without the session's own value
    csrf = _csrf(lea.get("/account/me").text)
    foreign = lea.post("/account/share", data={"csrf": csrf, **ASKED}, headers={"origin": SITE})
    assert foreign.status_code == 403
    assert _browser(app).post("/account/share", data=ASKED).headers["location"] == "/account/login"


@pytest.mark.parametrize("path", ["/.well-known/lantern-share", "/account/share"])
def test_a_wrong_address_is_refused_and_repeats_nothing(tmp_path: Path, path: str) -> None:
    lea = _signed(_bridge(tmp_path, sites=ON))
    for query in ("", f"{QUERY}&origin=https://boo.example.org", QUERY.replace("https", "boo"), "state=boo"):
        answer = lea.get(f"{path}?{query}", headers=HTML)
        assert answer.status_code == 400 and "boo" not in answer.text and "This link does not work" in answer.text


def test_signing_in_leads_back_to_the_page_and_the_last_asked_for_wins(tmp_path: Path) -> None:
    app = _bridge(tmp_path, sites=ON)
    _signed(app)
    browser = _browser(app)
    browser.get(f"/account/game?platform=switch&title_id={GAME}")
    sent = browser.get(PAGE)
    assert sent.headers["location"] == "/account/login"
    assert "lb_account_share" in browser.cookies and "lb_account_game" not in browser.cookies
    asked = browser.get("/account/login")
    assert "Sign in to choose whether to share your list of games." in asked.text
    _guarded(asked)
    done = browser.post("/account/login", data={"name": "lea", "password": WORD})
    assert f"url=/account/share?{QUERY.replace('&', '&amp;')}" in done.text
    _guarded(done)
    assert "lb_account_share" not in browser.cookies  # once


def test_past_the_most_the_last_added_go_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _bridge(tmp_path, sites=ON)
    lea = _signed(app)
    for n in (1, 3):
        (tmp_path / "games" / f"Tide {n} [0100ABCD000{n}0000][v0].nsp").write_bytes(b"tide" * n)
    app.state.runtime.cycle()
    space = app.state.admin_pages.space
    monkeypatch.setattr(space.shelves, "new", lambda user: {GAME: None})
    monkeypatch.setattr(links, "SHARED_LIMIT", 2)
    user = app.state.accounts.user("lea")
    assert space.shared(user, "switch") == [GAME, "0100ABCD00010000", "0100ABCD00030000"]
    monkeypatch.setattr(links, "SHARED_LIMIT", 3)
    assert _send(lea).json()["title_ids"] == ["0100ABCD00010000", GAME, "0100ABCD00030000"]


def test_the_operator_chooses_the_sites(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    page = boss.get("/admin/config/sites").text
    assert ATLAS_SITE in page

    def save(**fields: str) -> Any:
        return boss.post("/admin/config/sites", data={"csrf": _csrf(page), **fields})

    path = tmp_path / "state" / "config.toml"
    assert save(site_origins=ATLAS_SITE).status_code == 303
    assert not path.exists() or load(path).sites.enabled is None  # saved as it was: still nobody's choice
    wrong = save(sites="on", site_origins="games.example.org/shelf")
    assert wrong.status_code == 400 and "Write the address of a site on each line" in wrong.text
    assert save(sites="on", site_origins=" \n").status_code == 400
    typed = f"{ATLAS_SITE}/\r\nGames.example.org\r\n\r\nhttp://localhost:4173"
    assert save(sites="on", site_origins=typed).status_code == 303
    kept = load(path).sites
    assert kept.enabled and kept.origins == (ATLAS_SITE, SITE, "http://localhost:4173")
