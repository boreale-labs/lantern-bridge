# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The sheets of the games through the API: who may, the rules of the page held there too, and the filters of the
library that find what was written and what is left to complete. The games and the images are made up."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lantern_bridge import sheet_images
from lantern_bridge.api import BASE
from lantern_bridge.api.rights import BRIDGE_RIGHTS, MEMBER_RIGHTS
from lantern_bridge.api.routes import MOST_BODY
from test_account_pages import _operator
from test_api_reading import MOSS, TIDE, _bearer, _client, _member, _shelf
from test_sheet_images import gif, png

SHEET = f"/library/titles/{MOSS}/sheet"
#: Every address of this file that writes: the right it asks for.
_WRITES = (
    ("PATCH", SHEET),
    ("DELETE", SHEET),
    ("PUT", f"{SHEET}/images/icon"),
    ("POST", f"{SHEET}/images/screenshots"),
    ("DELETE", f"{SHEET}/images/icon"),
    ("DELETE", f"{SHEET}/images/screenshots/x"),
)
OF_THE_SHEETS: dict[tuple[str, str], tuple[str, None]] = dict.fromkeys(_WRITES, ("sheets.write", None))


def _do(app: Any, method: str, path: str, *, status: int = 200, rights: tuple[str, ...] = (), **how: Any) -> Any:
    rights = rights or ("library.read", "sheets.write", "sheets.age")
    answer = _client(app).request(method, BASE + path, headers=_bearer(app, *rights), **how)
    assert answer.status_code == status, answer.text
    return answer.json()


def test_a_sheet_is_read_written_and_left_to_the_sources_again(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    before = _do(app, "GET", SHEET)
    assert before["mine"] == {} and before["origin"]["name"] == "filename"
    assert {"icon", "description", "age"} <= set(before["missing"])

    asked = {"name": "Moss Garden Deluxe", "genres": ["puzzle"], "players": {"min": 1, "max": 4}, "summary": "Green."}
    after = _do(app, "PATCH", SHEET, json=asked)
    assert after["changed"] == ["name", "summary", "genres", "players"]
    assert after["mine"] == asked and after["name"] == "Moss Garden Deluxe" and after["origin"]["name"] == "custom"
    assert after["sources"]["name"] == before["name"]
    assert _do(app, "GET", f"/library/titles/{MOSS}")["name"] == "Moss Garden Deluxe"
    event = app.state.runtime.history.events()[0]
    assert event.kind == "sheet_edited" and event.actor.startswith("API: ")

    assert _do(app, "PATCH", SHEET, json=asked)["changed"] == [], "asking twice does it once"
    some = _do(app, "PATCH", SHEET, json={"summary": None, "genres": [], "developer": "Fern Works"})
    assert some["mine"] == {"name": "Moss Garden Deluxe", "players": asked["players"], "developer": "Fern Works"}

    gone = _do(app, "DELETE", SHEET)
    assert gone["mine"] == {} and gone["name"] == before["name"]


def test_what_a_sheet_cannot_carry_is_refused(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    for wrong in (
        {"genres": ["cooking"]},
        {"tags": ["one, two"]},
        {"release": "2026-13-01"},
        {"players": {"min": 4, "max": 1}},
        {"ratings": "PEGI:13"},
        {"colour": "green"},
    ):
        assert _do(app, "PATCH", SHEET, json=wrong, status=400)["code"] == "bad_request", wrong
    assert app.state.runtime.sheet_edits.get(MOSS) == {}
    _do(app, "GET", "/library/titles/0100ABCD12340000/sheet", status=404)


def test_a_rating_lower_than_the_sources_is_said_again(tmp_path: Path, monkeypatch: Any) -> None:
    app = _shelf(tmp_path)
    runtime = app.state.runtime
    monkeypatch.setattr("lantern_bridge.sheet_edits.age_said", lambda title: 18)
    refused = _do(app, "PATCH", SHEET, json={"ratings": "PEGI:7", "name": "Moss"}, status=409)
    assert refused["code"] == "to_confirm" and runtime.sheet_edits.get(MOSS) == {}, "nothing of it is kept"
    _do(app, "PATCH", SHEET, json={"ratings": "PEGI:7", "confirm": "PEGI:3"}, status=409)
    assert _do(app, "PATCH", SHEET, json={"ratings": "PEGI:7", "confirm": "PEGI:7"})["mine"] == {"ratings": "PEGI:7"}
    assert _do(app, "PATCH", SHEET, json={"ratings": "PEGI:7", "name": "Moss"})["changed"] == ["name"]


def test_images_are_put_judged_and_removed(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    one, two = png(8, 8), gif(6, 6)
    put = _do(app, "PUT", f"{SHEET}/images/icon", content=one)
    assert put["changed"] == ["icon"] and put["images"]["icon"]["shown"] == 1 and put["origin"]["icon"] == "upload"
    assert "icon" not in put["missing"] and put["images"]["icon"]["mine"][0]["width"] == 8

    _do(app, "POST", f"{SHEET}/images/screenshots", content=one)
    shots = _do(app, "POST", f"{SHEET}/images/screenshots", content=two)["images"]["screenshots"]["mine"]
    assert len(shots) == 2
    left = _do(app, "DELETE", f"{SHEET}/images/screenshots/{shots[0]['file']}")["images"]["screenshots"]["mine"]
    assert left == shots[1:]
    _do(app, "DELETE", f"{SHEET}/images/screenshots/{shots[0]['file']}", status=404)
    assert _do(app, "DELETE", f"{SHEET}/images/screenshots")["images"]["screenshots"]["mine"] == []
    assert _do(app, "DELETE", f"{SHEET}/images/icon")["images"]["icon"]["mine"] == []

    assert _do(app, "PUT", f"{SHEET}/images/icon", content=b"<svg/>", status=400)["code"] == "bad_request"
    _do(app, "PUT", f"{SHEET}/images/banner", content=png(5000, 1), status=400)
    big = png(8, 8) + bytes(sheet_images.MAX_IMAGE)
    assert _do(app, "PUT", f"{SHEET}/images/banner", content=big, status=413)["code"] == "too_large"
    wide = png(8, 8) + bytes(MOST_BODY)  # past what a document may weigh, and an image all the same
    _do(app, "PUT", f"{SHEET}/images/banner", content=wide)
    _do(app, "PATCH", SHEET, content=b" " * (MOST_BODY + 1), status=413)


def test_only_the_right_of_the_sheets_writes_them_and_no_member(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    every = tuple(r for r in BRIDGE_RIGHTS if r != "sheets.write")
    for method, path in OF_THE_SHEETS:
        _do(app, method, path, rights=every, status=403)
    assert "sheets.write" not in MEMBER_RIGHTS
    refused = _client(app).get(BASE + SHEET, headers=_member(app))
    assert refused.status_code == 403
    asked = _client(app).get(f"{BASE}/library/titles", headers=_member(app), params={"sheet": "edited"})
    assert asked.status_code == 403


def test_the_library_is_narrowed_to_what_was_written_and_what_is_to_complete(tmp_path: Path) -> None:
    app = _shelf(tmp_path)

    def found(sheet: str) -> list[str]:
        return [t["id"] for t in _do(app, "GET", "/library/titles", params={"sheet": sheet})["items"]]

    assert found("edited") == []
    assert MOSS in found("incomplete") and TIDE in found("no_icon")
    _do(app, "PUT", f"{SHEET}/images/icon", content=png(8, 8))
    assert found("edited") == [MOSS] and MOSS not in found("no_icon") and MOSS in found("incomplete")
    _do(app, "PATCH", SHEET, json={"description": "A garden.", "publisher": "Fern Works", "release": "2026-01-02"})
    _do(app, "PATCH", SHEET, json={"genres": ["puzzle"], "ratings": "PEGI:3"})
    _do(app, "POST", f"{SHEET}/images/screenshots", content=png(16, 9))
    assert MOSS not in found("incomplete") and MOSS in found("no_banner") and TIDE in found("incomplete")
    _do(app, "GET", "/library/titles", params={"sheet": "nothing"}, status=400)

    boss = _operator(app)
    page = boss.get("/admin/library?sheet=edited&view=list").text
    assert f"/admin/library/{MOSS}" in page and f"/admin/library/{TIDE}" not in page
    rows = boss.get("/admin/library/export?format=csv&sheet=edited").text
    assert MOSS in rows and TIDE not in rows
