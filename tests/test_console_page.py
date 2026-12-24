# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of a console: what it says of itself over the weeks it was played, its access, and the older addresses."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from lantern.telemetry import week_of
from lantern.uid import new_uid

from lantern_bridge.admin import shore, words
from lantern_bridge.config import TelemetryPlan
from lantern_bridge.telemetry import Sheet
from test_account_pages import _bridge, _operator, _post
from test_telemetry import API, APPS, CONSOLE, HOMEBREW, KART, QUEST, SHELF, SYSTEM, _again, _document, _full, _send

MONDAY = date(2026, 12, 21)


def _device(app: Any, name: str = "Switch") -> Any:
    return next(d for d in app.state.accounts.devices("lea") if d.device == name)


def _back(weeks: int) -> date:
    return MONDAY - timedelta(weeks=weeks)


def _sheet(weeks: int = 4, **by_week: int) -> Sheet:
    return Sheet([], weeks=weeks, by_week={week_of(_back(int(k[1:]))): n for k, n in by_week.items()})


def test_the_weeks_start_with_the_first_known_one_and_a_hole_is_not_a_zero() -> None:
    found = shore.weeks(_sheet(w0=30, w1=0, w3=600, w5=60), MONDAY + timedelta(days=3))
    assert [(w.monday, w.minutes) for w in found] == [
        (_back(5), 60),
        (_back(4), None),
        (_back(3), 600),
        (_back(2), None),
        (_back(1), 0),
        (_back(0), 30),
    ]
    assert [w.counted for w in found] == [False, False, True, True, True, True]
    assert shore.weeks(_sheet(), MONDAY) == []


def test_the_week_under_way_is_left_out_until_it_is_said_and_a_silent_console_has_unknown_weeks() -> None:
    assert [w.minutes for w in shore.weeks(_sheet(w1=60, w2=90), MONDAY)] == [90, 60]
    assert [w.minutes for w in shore.weeks(_sheet(w3=60), MONDAY)] == [60, None, None, None]
    assert shore.weeks(_sheet(w40=60), MONDAY) == []
    assert len(shore.weeks(_sheet(**{f"w{n}": 5 for n in range(30)}), MONDAY)) == shore.WEEKS


def test_the_shore_draws_every_week_and_says_what_is_not_known() -> None:
    held = shore.weeks(_sheet(w0=1080, w1=45, w3=0), MONDAY)
    wide = shore.draw(held, "fr", here=True).split("<svg")[1]
    assert re.findall(r'<text x="[^"]+" y="[^"]+">([^<]+)<', wide) == [
        "0\u00a0h",
        "?",
        "45\u00a0min",
        "18\u00a0h",
    ]
    assert wide.count('class="s-week') == 3 and wide.count('class="s-unknown"') == 1
    empty = shore.draw([], "en", here=False)
    assert "away" in empty and "s-pane" in empty and "s-week" not in empty and "<text" not in empty
    assert "style" not in empty  # the pages allow no inline style
    assert words.roughly(95) == "2\u00a0h" and words.roughly(59, "ja") == "59\u00a0分"


def test_a_console_that_shares_nothing_keeps_its_access(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _full(app)
    where = f"/admin/devices/{_device(app).id}"
    page = _operator(app).get(where).text
    assert "This console shares nothing with you" in page and "Its games stay with it" in page
    assert "Everything a player needs" in page and f'href="{where}/access"' in page
    assert 'class="s-week' not in page and "Sent by" not in page and 'class="tabs"' not in page


def test_with_telemetry_off_the_page_says_so_and_blames_nobody(tmp_path: Path) -> None:
    _full(_bridge(tmp_path))
    app = _again(tmp_path, TelemetryPlan(enabled=False))
    page = _operator(app).get(f"/admin/devices/{_device(app).id}").text
    assert "Telemetry is off" in page and "nobody agreed" not in page


def test_the_play_time_is_refused_or_unknown_and_never_zero(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console, boss = _full(app), _operator(app)
    where = f"/admin/devices/{_device(app).id}"
    _send(console, system=SYSTEM, apps=APPS)
    assert "Its play time is not known" in boss.get(where).text
    _send(console, system=SYSTEM, apps=APPS, refused=["play"])
    page = boss.get(where).text
    assert "Its play time is not shared" in page and "Not shared, by choice:" in page and 'class="s-week' not in page


def test_its_parts_are_tabs_and_a_strange_one_is_the_first(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), system=SYSTEM, apps=APPS, homebrew=HOMEBREW)
    boss, where = _operator(app), f"/admin/devices/{_device(app).id}"
    page = boss.get(where).text
    assert "view=games" in page and "view=homebrew" in page and "view=history" not in page
    assert QUEST in page and QUEST in boss.get(f"{where}?view=nothing").text
    assert QUEST not in boss.get(f"{where}?view=homebrew").text


def test_the_older_address_leads_to_the_console_and_to_its_history(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console, boss = _full(app), _operator(app)
    _send(console, apps=APPS)
    old, where = f"/admin/telemetry/lea/{CONSOLE}", f"/admin/devices/{_device(app).id}"
    assert boss.get(old).status_code == 303 and boss.get(old).headers["location"] == where
    assert boss.get(f"{old}?history=all").headers["location"] == f"{where}?history=all"
    # the same device in another console, later: each address still shows its own
    other = "B7rT2mXv9KpLw4ZsB1nYcE"
    app.state.admin_pages.lantern.telemetry.now = lambda: datetime.now(UTC) + timedelta(minutes=1)
    kart = [{"title_id": KART, "app_id": KART, "type": "base", "version_code": 0}]
    sent = _document(apps=kart, consent=new_uid())
    assert console.put(f"{API}/{other}/{SHELF}?platform=switch", json=sent).status_code == 201
    assert boss.get(f"/admin/telemetry/lea/{other}").headers["location"] == where
    first = boss.get(old).headers["location"]
    assert first == f"{where}?console={CONSOLE}"
    assert QUEST in boss.get(first).text and KART not in boss.get(first).text.split('class="heard"', 1)[1]
    page = boss.get(where).text
    assert KART in page and f"?console={CONSOLE}" in page


def test_the_house_is_lit_while_the_console_calls(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console, boss = _full(app), _operator(app)
    device = _device(app)
    _send(console, apps=APPS)
    where, seen = f"/admin/devices/{device.id}", app.state.runtime.traffic.clients[f"device:{device.id}"]
    assert 'class="shore"' in boss.get(where).text
    app.state.accounts._db.execute("UPDATE devices SET last_used = NULL")
    seen.last -= 3600
    assert 'class="shore away"' in boss.get(where).text


def test_the_access_is_changed_on_its_own_page_which_says_what_was_wrong(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _full(app)
    boss, where = _operator(app), f"/admin/devices/{_device(app).id}"
    page = boss.get(f"{where}/access").text
    for deed in ("rename", "rights", "suspend", "revoke"):
        assert f'action="{where}/{deed}"' in page and f'action="{where}/{deed}"' not in boss.get(where).text
    wrong = _post(boss, f"{where}/rename", f"{where}/access", name=" ")
    assert (
        wrong.status_code == 400
        and "A device name is 1 to 64" in wrong.text
        and f'action="{where}/rename"' in wrong.text
    )
    done = _post(boss, f"{where}/rename", f"{where}/access", name="Attic")
    assert done.headers["location"].startswith(f"{where}?m=") and "Attic" in boss.get(where).text
    assert boss.get("/admin/devices/d_0000000000000000/access").status_code == 404
