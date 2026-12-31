# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Reading everything through the API: what each list gives, to whom, and what no answer ever says."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import Rating, RatingCap

from lantern_bridge import health
from lantern_bridge.admin import presets, words
from lantern_bridge.api import BASE, reading
from lantern_bridge.api.reading import AT_LEAST, TOLD
from lantern_bridge.api.rights import BRIDGE_RIGHTS, MEMBER_RIGHTS
from lantern_bridge.compress import Job
from lantern_bridge.config import ApiPlan, FolderSource
from lantern_bridge.fleet import Census, Counts
from lantern_bridge.history import KEEP_DAYS, MAX_EVENTS, PRUNE_EVERY, History
from lantern_bridge.sources.tinfoil import LeftOut, UpstreamError
from test_account_pages import _bridge, _console, _pair

MOSS, TIDE, LONE = "0100ABCD00020000", "0100CCCC00000000", "0100DDDD00000000"
#: Every address of this lot, and the right it asks for.
READS = {
    "/library/titles": "library.read",
    f"/library/titles/{MOSS}": "library.read",
    "/library/arrivals": "library.read",
    "/library/homebrew": "library.read",
    "/library/issues": "library.read",
    "/library/ignored": "library.read",
    "/sources": "status.read",
    "/cache": "status.read",
    "/cache/files": "library.read",
    "/traffic": "status.read",
    "/tasks": "status.read",
    "/tasks/1": "status.read",
    "/journal": "journal.read",
    "/statistics": "statistics.read",
    "/statistics/days": "statistics.read",
}
FOR_MEMBERS = ("/library/titles", f"/library/titles/{MOSS}", "/library/arrivals", "/library/homebrew")


def _shelf(tmp_path: Path, **settings: Any) -> Any:
    """A bridge with two folders: a game with its update and an add-on, one held twice, an add-on without its game, a
    file nobody knows, and one that waits for its hash."""
    first, second = tmp_path / "games", tmp_path / "private place"
    for folder in (first, second):
        folder.mkdir(exist_ok=True)
    (first / "Moss Garden [0100ABCD00020800][v65536].nsp").write_bytes(b"update")
    (first / "Moss Garden DLC [0100ABCD00021001][v0].nsp").write_bytes(b"addon")
    (first / "Calm Tide [0100CCCC00000000][v0].nsp").write_bytes(b"tide")
    (second / "Calm Tide [0100CCCC00000000][v0].nsp").write_bytes(b"tide")
    (second / "Lone DLC [0100DDDD00001001][v0].nsp").write_bytes(b"lone")
    (second / "mystery.nsp").write_bytes(b"?")
    app = _bridge(
        tmp_path,
        sources=[FolderSource("games", first), FolderSource("more", second)],
        api=ApiPlan(True, True, tuple(MEMBER_RIGHTS)),
        **settings,
    )
    app.state.runtime.cycle(batch=50)
    (second / "Slow Boat [0100EEEE00000000][v0].nsp").write_bytes(b"boat")
    app.state.runtime._scanned_at = None
    app.state.runtime.cycle(batch=0)
    return app


def _client(app: Any) -> TestClient:
    return TestClient(app, base_url="http://bridge", client=("127.0.0.1", 50000), raise_server_exceptions=False)


def _bearer(app: Any, *rights: str, **how: Any) -> dict[str, str]:
    name = f"Script {time.monotonic_ns()}"
    return {"Authorization": f"Bearer {app.state.accounts.tokens.create(name, rights, made_by='boss', **how)[0]}"}


def _member(app: Any, name: str = "lea") -> dict[str, str]:
    return _bearer(app, "library.read", owner=app.state.accounts.user(name), member_rights=tuple(MEMBER_RIGHTS))


def _get(app: Any, path: str, headers: dict[str, str] | None = None, **params: Any) -> Any:
    right = READS.get(path, "library.read")
    answer = _client(app).get(BASE + path, headers=headers or _bearer(app, right), params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _names(document: Any) -> list[str]:
    return [item["name"] for item in document["items"]]


# -- who may read ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("path", "right"), READS.items())
def test_each_address_asks_for_its_right_and_no_other_gives_it(tmp_path: Path, path: str, right: str) -> None:
    app = _shelf(tmp_path)
    client = _client(app)
    assert client.get(BASE + path).status_code == 401
    refused = client.get(BASE + path, headers=_bearer(app, *(r for r in BRIDGE_RIGHTS if r != right)))
    assert refused.status_code == 403 and right in refused.json()["detail"]
    assert client.get(BASE + path, headers=_bearer(app, right)).status_code in (200, 404)


@pytest.mark.parametrize("path", READS)
def test_a_member_reads_the_library_and_nothing_of_the_bridge(tmp_path: Path, path: str) -> None:
    app = _shelf(tmp_path)
    answer = _client(app).get(BASE + path, headers=_member(app))
    assert answer.status_code == (200 if path in FOR_MEMBERS else 403), answer.text


def test_no_answer_names_a_folder_nor_what_a_shop_said(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    runtime = app.state.runtime
    runtime._reach("more", runtime.stats.sources["more"], UpstreamError("https://shop.example.org/key-abc said 502"))
    runtime.history.event("backup_failed", detail="/srv/private place is full")
    runtime.history.event("settings", "boss (owner)", "saved from 192.0.2.7: name", actor="boss")
    everything = _bearer(app, *BRIDGE_RIGHTS)
    for path in READS:
        text = _client(app).get(BASE + path, headers=everything).text
        for secret in ("private place", str(tmp_path), "shop.example.org", "192.0.2.7"):
            assert secret not in text, path


# -- the library --------------------------------------------------------------------------------------


def test_the_titles_come_by_name_with_what_the_bridge_holds_of_each(tmp_path: Path) -> None:
    found = _get(_shelf(tmp_path), "/library/titles")
    assert _names(found) == ["Calm Tide", "Lone DLC", "Moss Garden", "Slow Boat"] and found["total"] == 4
    assert "next" not in found
    tide, _, moss, boat = found["items"]
    assert moss["id"] == MOSS and moss["types"] == ["base", "update", "dlc"] and moss["version"] == 65536
    assert moss["files"] == 3 and moss["sources"] == ["games"] and moss["pending"] == 0 and moss["arrived"]
    assert tide["files"] == 2 and tide["sources"] == ["games", "more"] and tide["size"] == 4
    assert boat["pending"] == 1 and "arrived" not in boat


@pytest.mark.parametrize(
    ("asked", "names"),
    [
        ({"q": "moss"}, ["Moss Garden"]),
        ({"q": "0100cccc"}, ["Calm Tide"]),
        ({"type": "dlc"}, ["Lone DLC", "Moss Garden"]),
        ({"source": "more"}, ["Calm Tide", "Lone DLC", "Slow Boat"]),
        ({"state": "pending"}, ["Slow Boat"]),
        ({"state": "check"}, ["Calm Tide", "Lone DLC"]),
        ({"source": "nowhere"}, []),
    ],
)
def test_the_titles_are_narrowed(tmp_path: Path, asked: dict[str, Any], names: list[str]) -> None:
    found = _get(_shelf(tmp_path), "/library/titles", **asked)
    assert _names(found) == names and found["total"] == len(names)


def test_a_filter_that_means_nothing_is_refused_not_ignored(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    for path, asked in (
        ("/library/titles", {"type": "game"}),
        ("/library/titles", {"state": "x"}),
        ("/library/titles", {"page_size": "0"}),
        ("/library/titles", {"q": "x" * 101}),
        ("/library/titles", {"cursor": "c_forged.x"}),
        ("/journal", {"family": "nothing"}),
        ("/journal", {"since": "yesterday"}),
        ("/library/arrivals", {"since": "2026-13-01T00:00:00Z"}),
        ("/statistics", {"day": "today"}),
        ("/statistics/days", {"days": "401"}),
        ("/traffic", {"days": "91"}),
    ):
        answer = _client(app).get(BASE + path, headers=_bearer(app, READS[path]), params=asked)
        assert answer.status_code == 400 and answer.json()["code"] == "bad_request", (path, asked)


def test_pages_follow_each_other_and_a_cursor_serves_its_own_list_only(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    mine, path = _bearer(app, "library.read"), "/library/titles"
    seen: list[str] = []
    following: dict[str, str] = {}
    while True:
        page = _get(app, path, mine, page_size=1, **following)
        assert len(page["items"]) == 1 and page["total"] == 4
        seen += _names(page)
        if "next" not in page:
            break
        following = {"cursor": page["next"]}
    assert seen == ["Calm Tide", "Lone DLC", "Moss Garden", "Slow Boat"]
    for who, asked in ((mine, {"q": "moss"}), (_member(app), {})):
        answer = _client(app).get(BASE + path, headers=who, params={**following, **asked})
        assert answer.status_code == 400


def test_a_title_gives_its_files_each_with_an_id_of_its_own(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    tide = _get(app, f"/library/titles/{TIDE}")
    first, second = tide["files"]
    assert (first["served"], second["served"]) == (True, False) and first["sha256"] == second["sha256"]
    assert first["name"] == second["name"] == "Calm Tide [0100CCCC00000000][v0].nsp"
    assert first["id"] != second["id"] and first["id"].startswith("f_")
    assert _get(app, f"/library/titles/{TIDE}") == tide, "an id does not change"
    assert [f["type"] for f in _get(app, f"/library/titles/{MOSS}")["files"]] == ["base", "update", "dlc"]
    gone = _client(app).get(f"{BASE}/library/titles/0100000000000000", headers=_bearer(app, "library.read"))
    assert gone.status_code == 404


def test_the_last_arrivals_come_first_and_can_start_at_a_date(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    with sqlite3.connect(tmp_path / "state" / "activity.sqlite3") as db:
        db.execute("UPDATE arrivals SET time = 1000000 WHERE app_id = ?", (TIDE,))
    found = _get(app, "/library/arrivals")
    assert found["total"] == 5 and found["items"][-1]["app_id"] == TIDE, "held twice, it came once"
    assert found["items"][-1]["arrived"] == "1970-01-12T13:46:40Z"
    assert {i["title_id"] for i in found["items"]} == {MOSS, TIDE, LONE}
    assert _get(app, "/library/arrivals", since="2020-01-01T00:00:00Z")["total"] == 4


def test_what_to_check_and_what_is_left_out_are_said_without_a_path(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    issues = _get(app, "/library/issues")["items"]
    assert [(i["kind"], i["title_id"]) for i in issues] == [("same_content", TIDE), ("no_base", LONE)]
    app.state.runtime.stats.left_out["games"] = [LeftOut("a/b/part.nsp", 5, "parts", "/srv/private place")]
    ignored = _get(app, "/library/ignored")
    assert [(i["source"], i["name"], i["reason"], i["assignable"]) for i in ignored["items"]] == [
        ("games", "part.nsp", "parts", False),
        ("more", "mystery.nsp", "id", True),
    ]


def test_a_title_just_read_is_there_once_the_library_is_read_again(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    assert _get(app, "/library/titles")["total"] == 4
    (tmp_path / "games" / "New Dawn [0100FFFF00000000][v0].nsp").write_bytes(b"new")
    app.state.runtime._scanned_at = None
    app.state.runtime.cycle(batch=50)
    app.state.runtime.browser.forget()
    assert _get(app, "/library/titles")["total"] == 5


# -- a member sees what their console sees ----------------------------------------------------------


def _rate(app: Any, title_id: str, age: str) -> None:
    projection = app.state.runtime.projection
    rated = replace(projection.title(title_id), ratings=[Rating(system="PEGI", rating=age)])
    projection.library.add_title(rated)
    projection._titles[title_id] = rated


def _on_a_console(app: Any) -> set[str]:
    console = _console(app, _pair(app, "lea", "Switch", presets.PRESETS["full"]))
    return {a["title_id"] for a in console.get("/api/lantern/v1/apps?platform=switch").json()["items"]}


@pytest.mark.parametrize(
    ("cap", "seen"),
    [
        (None, {MOSS, TIDE, LONE}),
        (RatingCap(age=12), {TIDE, LONE}),
        (RatingCap(age=12, unrated="hide"), {TIDE}),
        (RatingCap(age=3, unrated="hide"), set()),
    ],
)
def test_a_member_sees_what_their_console_does_under_the_same_age_limit(
    tmp_path: Path, cap: RatingCap | None, seen: set[str]
) -> None:
    app = _shelf(tmp_path)
    _rate(app, MOSS, "18")
    _rate(app, TIDE, "7")
    headers = _member(app)
    assert _get(app, "/library/titles", headers)["total"] == 3, "before the limit"
    app.state.accounts.update_user("lea", rating_cap=cap)
    assert _on_a_console(app) == seen
    found = _get(app, "/library/titles", headers)
    assert {t["id"] for t in found["items"]} == seen and found["total"] == len(seen)
    arrived = _get(app, "/library/arrivals", headers)
    assert {t["title_id"] for t in arrived["items"]} == seen
    for title_id in (MOSS, TIDE, LONE):
        answer = _client(app).get(f"{BASE}/library/titles/{title_id}", headers=headers)
        assert answer.status_code == (200 if title_id in seen else 404)
    assert _get(app, "/library/titles")["total"] == 4, "the bridge's own token has no age limit"


def test_a_member_is_told_nothing_of_how_the_bridge_is_made(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    headers = _member(app)
    for item in _get(app, "/library/titles", headers)["items"]:
        assert not {"sources", "files", "pending"} & set(item)
    (only,) = _get(app, f"/library/titles/{TIDE}", headers)["files"]
    assert not {"id", "source", "name", "served", "by_hand", "conflict"} & set(only) and only["sha256"]
    for asked in ({"source": "more"}, {"state": "pending"}):
        answer = _client(app).get(f"{BASE}/library/titles", headers=headers, params=asked)
        assert answer.status_code == 403, "a filter would tell what the fields do not"


def test_a_homebrew_above_the_age_limit_is_hidden_from_a_member(tmp_path: Path, monkeypatch: Any) -> None:
    from types import SimpleNamespace

    app = _shelf(tmp_path)

    def entry(name: str, age: str) -> Any:
        return SimpleNamespace(
            id=f"org.example.{name}",
            name=name,
            effective_kind="app",
            author=None,
            version="1.0",
            build=1,
            summary=None,
            updated=None,
            ratings=[Rating(system="PEGI", rating=age)],
        )

    monkeypatch.setattr(app.state.runtime.projection.library, "homebrew", lambda _: [entry("b", "18"), entry("a", "3")])
    assert _names(_get(app, "/library/homebrew")) == ["a", "b"]
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=12))
    found = _get(app, "/library/homebrew", _member(app))
    assert _names(found) == ["a"] and found["total"] == 1


# -- the sources, the traffic and the tasks ----------------------------------------------------------


def test_a_source_says_how_it_is_in_a_code(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    games, more = _get(app, "/sources")["items"]
    assert (games["id"], games["kind"], games["status"]) == ("games", "folder", "ok")
    assert games["hashed"] == 4 and games["pending"] == 0 and games["read"] and "problem" not in games
    assert (more["hashed"], more["pending"], more["ignored"]) == (2, 1, 1)
    runtime = app.state.runtime
    runtime._reach("more", runtime.stats.sources["more"], OSError(2, "gone", "/private place"))
    more = _get(app, "/sources")["items"][1]
    assert (more["status"], more["problem"]) == ("fail", "unreachable")
    checks = _client(app).get(f"{BASE}/status", headers=_bearer(app, "status.read")).json()["checks"]
    assert {"kind": "source", "source": "more", "status": "fail", "problem": "unreachable"} in checks


def test_every_check_that_is_not_ok_has_a_code(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    runtime = app.state.runtime
    state = runtime.stats.sources["games"]
    for change, code in (
        ({"degraded": True, "error": "x"}, "failing"),
        ({"degraded": True, "error": None}, "slow"),
        ({"degraded": False, "reachable": None}, "unread"),
        ({"reachable": True, "scanned": 1.0}, "stale"),
    ):
        for name, value in change.items():
            setattr(state, name, value)
        assert code in {c.code for c in health.run(runtime)}
    runtime.index_problems = ["row 3"]
    assert "damaged" in {c.code for c in health.run(runtime)}
    assert all(bool(c.code) == (c.status != health.OK) for c in health.run(runtime))


def test_the_traffic_is_totals_and_names_no_machine(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    console = _console(app, _pair(app, "lea", "Kitchen", presets.PRESETS["full"]))
    console.get("/api/lantern/v1/apps?platform=switch")
    app.state.runtime.traffic.flush(force=True)
    answer = _get(app, "/traffic", days=2)
    assert len(answer["days"]) == 2 and answer["days"][-1]["requests"] >= 1 and answer["transfers"] == 0
    assert "Kitchen" not in str(answer) and "203.0.113" not in str(answer) and "lea" not in str(answer)


def test_a_task_says_how_far_it_is_and_not_which_file(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    job = Job(7, "more", "deep/Calm Tide.nsp", TIDE, "Calm Tide.nsp", "compress", "nsz", state="running")
    job.progress, job.message = 0.5, "/srv/private place"
    app.state.compressor._jobs.append(job)
    (task,) = _get(app, "/tasks")["items"]
    assert (task["id"], task["kind"], task["state"], task["progress"]) == ("7", "compress", "running", 0.5)
    assert task["title_id"] == TIDE and "deep" not in str(task) and "private" not in str(task)
    headers = _bearer(app, "status.read")
    assert _client(app).get(f"{BASE}/tasks/7", headers=headers).json()["state"] == "running"
    assert _client(app).get(f"{BASE}/tasks/8", headers=headers).status_code == 404


# -- the journal --------------------------------------------------------------------------------------


def test_the_journal_is_read_by_pages_and_narrowed(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    history = app.state.runtime.history
    old = time.time() - 40 * 86400
    history.event("paired", "lea", "Kitchen", now=old, actor="boss")
    for n in range(5):
        history.event("revoked", "zoe" if n % 2 else "lea", f"Switch {n}", actor="boss")
    page = _get(app, "/journal", kind="revoked", page_size=2)
    assert [e["detail"] for e in page["items"]] == ["Switch 4", "Switch 3"] and page["total"] == 5
    history.event("revoked", "lea", "Meanwhile")
    rest = _get(app, "/journal", kind="revoked", page_size=10, cursor=page["next"])
    assert [e["detail"] for e in rest["items"]] == ["Switch 2", "Switch 1", "Switch 0"]
    assert [e["kind"] for e in _get(app, "/journal", family="consoles", subject="lea")["items"]].count("paired") == 1
    moment = datetime.fromtimestamp(old + 86400, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert _get(app, "/journal", family="consoles", since=moment)["total"] == 6
    (first,) = _get(app, "/journal", family="consoles", until=moment)["items"]
    assert first == {
        "time": datetime.fromtimestamp(old, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kind": "paired",
        "family": "consoles",
        "subject": "lea",
        "detail": "Kitchen",
        "actor": "boss",
    }


def test_the_detail_of_a_line_is_only_given_where_it_was_looked_at(tmp_path: Path) -> None:
    kinds = {kind for _, _, some in words.FAMILIES for kind in some}
    unsaid = {
        "source_down",
        "connection_down",
        "source_degraded",
        "index_rebuilt",
        "index_corrupt",
        "settings",
        "restored",
        "backup_failed",
    }
    assert kinds - TOLD == unsaid, "a new kind: say whether its detail may leave the bridge"
    app = _shelf(tmp_path)
    app.state.runtime.history.event("something_new", "games", "/srv/private place")
    line = _get(app, "/journal")["items"][0]
    assert line["kind"] == "something_new" and "detail" not in line and "family" not in line


def test_the_journal_stays_within_its_size_without_a_restart(tmp_path: Path) -> None:
    assert MAX_EVENTS == 50_000
    history = History(tmp_path / "a.sqlite3")
    old = time.time() - (KEEP_DAYS + 1) * 86400
    with sqlite3.connect(tmp_path / "a.sqlite3") as db:
        db.executemany("INSERT INTO events VALUES (?, 'scan', '', '', '')", [(old,)] * 10)
        db.executemany("INSERT INTO events VALUES (?, 'scan', '', '', '')", [(time.time(),)] * MAX_EVENTS)
    for _ in range(PRUNE_EVERY):
        history.event("scan")
    assert history.count_events() == MAX_EVENTS
    assert len(history.about("nobody", ["scan"])) == 0
    history.close()


# -- the statistics ---------------------------------------------------------------------------------


def _count(app: Any, day: date, consoles: int, **more: int) -> None:
    said: Census = {
        ("consoles", "", ""): consoles,
        ("stale", "", ""): 1,
        ("games", "late", ""): 2,
        ("games", "current", ""): consoles - 2,
        ("games", "unknown", ""): 0,
        **{("firmware", "", name.replace("_", ".")[1:]): n for name, n in more.items()},
    }
    app.state.runtime.counts.write(day, said)


def test_the_statistics_are_totals_and_a_rare_value_is_not_named(tmp_path: Path) -> None:
    app, today = _shelf(tmp_path), datetime.now(UTC).date()
    _count(app, today, 13, v23_6_0=8, v22_1_0=3, v19_0_1=2)
    found = _get(app, "/statistics")
    assert found["day"] == today.isoformat() and found["consoles"] == 13 and found["minimum"] == AT_LEAST == 5
    assert found["firmware"] == {"values": [{"version": "23.6.0", "consoles": 8}], "others": 5}
    assert found["games"] == {"late": 2, "current": 11, "unknown": 0}
    assert "19.0.1" not in str(found) and "22.1.0" not in str(found)


def test_under_five_consoles_nothing_is_counted_for_a_token(tmp_path: Path) -> None:
    app, today = _shelf(tmp_path), datetime.now(UTC).date()
    assert _get(app, "/statistics") == {"schema": 1, "minimum": 5}
    _count(app, today, 4, v23_6_0=4)
    _count(app, today - timedelta(days=1), 6, v23_6_0=6)
    assert _get(app, "/statistics") == {"schema": 1, "minimum": 5}
    assert _get(app, "/statistics", day=(today - timedelta(days=1)).isoformat())["consoles"] == 6
    days: Mapping[str, Any] = _get(app, "/statistics/days", days=30)
    assert [(d["day"], d["consoles"]) for d in days["items"]] == [((today - timedelta(days=1)).isoformat(), 6)]


# -- a big bridge --------------------------------------------------------------------------------------


def test_a_library_just_past_its_time_is_given_at_once_and_read_again_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _shelf(tmp_path)
    shelves = reading.Shelves(app.state.runtime)
    first = shelves.now()
    assert shelves.now() is first
    monkeypatch.setattr(reading, "FRESH", -1.0)
    assert shelves.now() is first
    until = time.monotonic() + 10
    while shelves.now() is first:
        assert time.monotonic() < until, "it was never read again"
        time.sleep(0.01)


def test_a_library_read_long_ago_or_changed_by_hand_is_read_again_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _shelf(tmp_path)
    shelves = reading.Shelves(app.state.runtime)
    first = shelves.now()
    app.state.runtime.browser.forget()
    second = shelves.now()
    assert second is not first and shelves.now() is second
    monkeypatch.setattr(reading, "FRESH", -1.0)
    monkeypatch.setattr(reading, "STALE", -1.0)
    assert shelves.now() is not second


def test_the_counts_are_read_for_the_figures_asked_for_only(tmp_path: Path) -> None:
    counts = Counts(tmp_path / "counts.sqlite3")
    day = date(2026, 12, 1)
    counts.write(day, {("consoles", "", ""): 9, ("app", "Pulka", "1.0"): 7})
    assert counts.read(day, day, ("consoles",)) == {day: {("consoles", "", ""): 9}}
    assert len(counts.read(day, day)[day]) == 2
