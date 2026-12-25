# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the maintenance: the form that plans it, the bar of every page, and what the status page says."""

from __future__ import annotations

import html
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge.admin import maintenance_page
from lantern_bridge.admin.i18n import LANGUAGES
from lantern_bridge.composer import ComposeError
from lantern_bridge.maintenance import Window
from test_account_pages import _bridge, _browser, _operator, _signed
from test_admin import PASSWORD, _csrf

T = 1_800_000_000.0
HOUR = 3600.0
PATH = "/admin/maintenance"
USUAL = {"leaves": "now", "lasts": "60", "resume": "1", "grace": "15", "spoken": "en", "text": "", "seen": "0"}


def _send(client: Any, path: str = PATH, **fields: str) -> Any:
    return client.post(path, data={"csrf": _csrf(client.get(PATH).text), **fields})


def _at(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plain(page: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", page)).split())


def _role(app: Any, name: str, role: str) -> Any:
    assert app.state.admin.add(name, role, PASSWORD) is None
    client = _browser(app, "http://bridge.lan", "192.168.1.9")
    assert client.post("/admin/login", data={"name": name, "password": PASSWORD}).status_code == 303
    return client


# -- the form ------------------------------------------------------------------------------------------------


def test_it_is_begun_changed_made_longer_and_ended(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, keeper = _operator(app), app.state.maintenance
    page = _plain(boss.get(PATH).text)
    assert "Put in maintenance" in page and "No console is downloading now." in page and "End it" not in page

    sent = _send(boss, **{**USUAL, "text": "  A larger   disk. ", "text-fr": "Un plus grand disque."})
    assert sent.status_code == 303 and sent.headers["location"].endswith("/admin/maintenance?m=work_begun")
    window = keeper.window
    assert keeper.active and window.end - window.start == pytest.approx(HOUR)
    assert window.text == {"en": "A larger disk.", "fr": "Un plus grand disque."} and window.grace == 900
    assert [e.actor for e in app.state.runtime.history.events(100) if e.kind == "maintenance_started"] == ["boss"]

    page = boss.get(PATH).text
    assert "In maintenance: the consoles wait." in page and 'name="leaves"' not in page
    assert 'value="A larger disk."' in page and 'value="Un plus grand disque."' in page and "<details" in page
    seen, end = str(window.id), window.end
    assert _send(boss, **{**USUAL, "seen": seen, "lasts": "keep", "resume": ""}).headers["location"].endswith("changed")
    assert keeper.window.end == end and not keeper.window.resume and keeper.window.text is None

    longer = _send(boss, f"{PATH}/longer", seen=seen, next="/admin/library")
    assert longer.headers["location"].endswith("/admin/library?m=work_longer")
    assert keeper.window.end == pytest.approx(end + 1800)
    assert "It lasts 30 minutes longer." in boss.get("/admin/library?m=work_longer").text

    over = _send(boss, f"{PATH}/end", seen=seen, next="/admin/status")
    assert over.headers["location"].endswith("/admin/status?m=work_over") and keeper.window is None
    assert "The last one:" in boss.get(PATH).text


def test_it_is_planned_for_later_and_called_off(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, keeper = _operator(app), app.state.maintenance
    start = float(int(time.time()) + 3 * 86400)
    fields = {**USUAL, "leaves": "later", "when": "2020-01-01T00:00", "at": _at(start), "lasts": "0"}
    assert _send(boss, **fields).headers["location"].endswith("work_planned")
    assert keeper.window.start == start and keeper.window.end is None and not keeper.active
    seen = str(keeper.window.id)
    assert "Maintenance planned:" in _plain(boss.get(PATH).text)
    assert "Maintenance planned:" not in _plain(boss.get("/admin/library").text)  # not before the day it takes place
    assert "End the maintenance" not in boss.get(PATH).text

    assert _send(boss, **{**fields, "seen": seen, "at": _at(start - 3 * 86400 + 7200)}).status_code == 303
    assert "Maintenance planned:" in _plain(boss.get("/admin/library").text)
    assert _send(boss, f"{PATH}/end", seen=seen).headers["location"].endswith("/admin/maintenance?m=work_off")
    assert keeper.window is None


def test_what_another_did_meanwhile_is_not_undone(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, keeper = _operator(app), app.state.maintenance
    window = keeper.plan(lasts=HOUR, text="Theirs")
    for path, fields in (("", USUAL), ("/longer", {"seen": "0"}), ("/end", {"seen": "x"})):
        moved = _send(boss, PATH + path, **fields)
        assert moved.headers["location"].endswith("/admin/maintenance?m=work_moved"), path
    assert keeper.window == window
    keeper.stop()
    assert _send(boss, f"{PATH}/longer", seen=str(window.id)).headers["location"].endswith("work_moved")
    for elsewhere in ("//example.org", "https://example.org", "/admin//example.org", "/admin/x?y=1", "/account"):
        assert _send(boss, f"{PATH}/end", seen="0", next=elsewhere).headers["location"].split("?")[0].endswith(PATH)


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"lasts": "keep"}, "Choose one of the lengths."),
        ({"lasts": "-5"}, "Choose one of the lengths."),
        ({"leaves": "later", "at": "", "when": ""}, "fault-when"),
        ({"leaves": "later", "at": "2020-01-01T00:00:00Z", "when": "2020-01-01T00:00"}, "fault-when"),
        ({"text": "x" * 600}, "This text is too long: a sentence or two is enough."),
        ({"text-de": "x" * 600}, "This text is too long: a sentence or two is enough."),
        ({"lasts": "99999"}, "A maintenance lasts seven days at most."),
    ],
)
def test_a_form_that_is_not_right_comes_back_as_it_was_typed(tmp_path: Path, fields: dict[str, str], said: str) -> None:
    app = _bridge(tmp_path)
    answer = _send(_operator(app), **{"text": "Kept words", **USUAL, **fields})
    assert answer.status_code == 400 and said in answer.text and app.state.maintenance.window is None
    if "fault-" in said:
        assert 'aria-describedby="fault-when"' in answer.text


def test_the_form_opens_on_the_maintenance_there_is() -> None:
    filled = maintenance_page.filled
    assert filled(None, False, T, "fr")["spoken"] == "fr"
    ends = {
        (None, True): "0",
        (T + HOUR, False): "60",
        (T + HOUR, True): "keep",
        (T + 100, False): "keep",
        (T, True): "60",
    }
    for (end, active), lasts in ends.items():
        assert filled(Window(1, T, end, True, 0, None, active), active, T, "en")["lasts"] == lasts, (end, active)
    texts = filled(Window(1, T, None, True, 0, {"fr": "Oui", "de": "Ja"}, True), True, T, "en")
    assert (texts["spoken"], texts["text"], texts["text-de"]) == ("fr", "Oui", "Ja")
    with pytest.raises(ComposeError, match="Its end is past"):
        maintenance_page.asked({"lasts": "keep"}, Window(1, T - 9, T, False, 0, None, True), T)


# -- the bar -------------------------------------------------------------------------------------------------


def test_every_page_has_the_bar_and_only_who_may_act_has_its_buttons(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, ines = _operator(app), _role(app, "ines", "observer")
    assert ines.get(PATH).status_code == 403 and ines.get(f"{PATH}/bar").status_code == 200
    assert "bar" not in boss.get("/admin/api/badges").json()
    window = app.state.maintenance.plan(lasts=HOUR)
    for page in ("/admin/", "/admin/library", "/admin/config", "/admin/accounts", "/admin/status"):
        text = boss.get(page).text
        assert "In maintenance: the consoles wait." in text and f'action="{PATH}/end"' in text, page
        assert 'href="/admin/maintenance">See or change it' in text, page
    text = ines.get("/admin/").text
    assert (
        "In maintenance: the consoles wait." in text
        and f"{PATH}/" not in text
        and 'href="/admin/maintenance"' not in text
    )
    refused = ines.post(f"{PATH}/end", data={"csrf": _csrf(boss.get(PATH).text), "seen": str(window.id)})
    assert refused.status_code == 403 and app.state.maintenance.active

    mark = boss.get("/admin/api/badges").json()["bar"]
    assert (
        f'data-bar="{mark}"' in boss.get("/admin/library").text and ines.get("/admin/api/badges").json()["bar"] == mark
    )
    alone = boss.get(f"{PATH}/bar").text
    assert "<main" not in alone and "End it" in alone and "See or change it" in alone
    assert "See or change it" not in boss.get(f"{PATH}/bar?own").text
    app.state.maintenance.extend(60)
    assert boss.get("/admin/api/badges").json()["bar"] != mark
    assert (
        _browser(app, "http://bridge.lan", "192.168.1.9").get(f"{PATH}/bar").status_code == 303
    )  # and nothing of it to a stranger


def test_the_bar_says_how_it_ends(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, keeper = _operator(app), app.state.maintenance
    now = keeper.clock
    said = {
        "It ends by itself:": {"lasts": HOUR},
        "You end it yourself.": {"lasts": HOUR, "resume": False},
        "No end is set.": {},
    }
    for words, asked in said.items():
        keeper.plan(**asked)
        page = _plain(boss.get("/admin/library").text)
        assert words in page and ("30 more minutes" in page) == ("lasts" in asked), words
    keeper.plan(lasts=HOUR, resume=False)
    keeper.clock = lambda: now() + 2 * HOUR
    assert "The end was expected" in _plain(boss.get("/admin/library").text)
    assert 'value="keep"' not in boss.get(PATH).text


# -- the status pages ----------------------------------------------------------------------------------------


def test_the_status_page_says_it_and_a_stranger_reads_only_that_there_is_one(tmp_path: Path) -> None:
    app = _bridge(tmp_path, status_page="everyone")
    lea, stranger, keeper = _signed(app), _browser(app), app.state.maintenance
    page = "/account/status"
    assert "aintenance" not in lea.get(page).text
    keeper.plan(start=time.time() + 5 * 86400, lasts=HOUR, text={"en": "A larger disk.", "fr": "Un plus grand disque."})
    assert "Maintenance planned:" in _plain(lea.get(page).text) and "aintenance" not in stranger.get(page).text
    keeper.stop()
    keeper.plan(lasts=HOUR, text={"en": "A larger disk.", "fr": "Un plus grand disque."})
    text = _plain(lea.get(page).text)
    assert "In maintenance" in text and "A larger disk." in text and "Expected end:" in text
    assert "Un plus grand disque." in lea.get(page, headers={"accept-language": "fr"}).text
    text = _plain(stranger.get(page).text)
    assert "In maintenance" in text and "larger disk" not in text and "Expected end" not in text


@pytest.mark.parametrize("lang", list(LANGUAGES))
def test_the_page_is_in_every_language(tmp_path: Path, lang: str) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    app.state.maintenance.plan(lasts=HOUR)
    page = boss.get(PATH, headers={"accept-language": lang})
    assert page.status_code == 200 and "{when}" not in _plain(page.text)
    assert ("the consoles wait." in page.text) == (lang == "en")
