# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The clean up page: what the folders could do without. It proposes and deletes nothing."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from lantern_bridge import cleanup
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource, load, save
from lantern_bridge.history import History
from lantern_bridge.runtime import Runtime
from lantern_bridge.traffic import Transfer
from test_admin import PASSWORD, _admin, _colleague, _csrf

GAME, UPDATE = "0100ABCD00010000", "0100ABCD00010800"
EDITION, EDITION_UPDATE = "04001111222E0001", "04001111222E0801"
DAY = 86400.0

FILES = {
    f"Moss [{GAME}][v0].nsp": b"base" * 10,
    f"copy/Moss [{GAME}][v0].nsp": b"base" * 10,
    f"Moss [{GAME}][v0].nsz": b"packed",
    f"Moss [{UPDATE}][v65536].nsp": b"old" * 5,
    f"Moss [{UPDATE}][v131072].nsp": b"new" * 7,
}


def _bridge(tmp_path: Path, files: dict[str, bytes]) -> tuple[Runtime, Path]:
    games = tmp_path / "games"
    for name, data in files.items():
        (games / name).parent.mkdir(parents=True, exist_ok=True)
        (games / name).write_bytes(data)
    config = Config(uid=new_uid(), sources=[FolderSource("games", games)], atlas=False)
    bridge = Runtime(config, tmp_path / "state", MemoryLibrary())
    for _ in range(3):
        bridge.cycle()
    return bridge, games


def _report(bridge: Runtime, *, later: float = 0.0, window: int = 90) -> cleanup.Report:
    since, taken = bridge.history.taken()
    return cleanup.report(
        bridge.browser.catalog().titles,
        bridge.roots,
        since=since,
        taken=taken,
        arrived=bridge.history.arrivals(),
        window=window,
        kept=bridge.cleanup_kept,
        now=time.time() + later,
    )


def _named(report: cleanup.Report, games: Path, kind: str) -> list[str]:
    return sorted(
        Path(p).relative_to(games).as_posix() for p in cleanup.paths(x for x in report.lines if x.kind == kind)
    )


def test_old_updates_and_duplicates_are_listed_and_nothing_is_touched(tmp_path: Path) -> None:
    bridge, games = _bridge(tmp_path, FILES)
    report = _report(bridge)
    assert _named(report, games, "old_update") == [f"Moss [{UPDATE}][v65536].nsp"]
    assert len(_named(report, games, "same_content")) == 1
    # of two files for one version the smallest stays
    assert _named(report, games, "same_version") == sorted(
        {f"Moss [{GAME}][v0].nsp", f"copy/Moss [{GAME}][v0].nsp"} - set(_named(report, games, "same_content"))
    )
    assert cleanup.gain(report.lines) == 40 + 40 + 15
    assert sorted(p.relative_to(games).as_posix() for p in games.rglob("*") if p.is_file()) == sorted(FILES)


def test_two_names_for_one_file_are_never_a_duplicate(tmp_path: Path) -> None:
    bridge, games = _bridge(tmp_path, {f"Moss [{GAME}][v0].nsp": b"base"})
    os.link(games / f"Moss [{GAME}][v0].nsp", games / f"Again [{GAME}][v0].nsp")
    for _ in range(3):
        bridge.cycle()
    bridge.browser.forget()
    assert _report(bridge).lines == []


def test_a_switch_2_edition_beside_its_game_is_not_superseded(tmp_path: Path) -> None:
    bridge, _ = _bridge(
        tmp_path,
        {
            f"Moss [{GAME}][v0].nsp": b"game",
            f"Moss [{UPDATE}][v65536].nsp": b"update",
            f"Moss Edition [{EDITION}][v0].nsp": b"edition",
            f"Moss Edition [{EDITION_UPDATE}][v131072].nsp": b"edition update",
        },
    )
    assert [x.kind for x in _report(bridge).lines] == []


def test_a_game_is_proposed_as_untaken_only_once_counted_long_enough(tmp_path: Path) -> None:
    bridge, _ = _bridge(tmp_path, {f"Moss [{GAME}][v0].nsp": b"base"})
    assert not _report(bridge, later=20 * DAY).counted and _report(bridge, later=20 * DAY).lines == []
    assert _report(bridge, later=40 * DAY).lines == []  # it came less than 90 days ago
    (line,) = _report(bridge, later=100 * DAY).lines
    assert line.kind == "untaken" and line.last is None and line.size == 4
    bridge.history.sent_title(GAME)
    assert _report(bridge, later=60 * DAY).lines == []
    (line,) = _report(bridge, later=100 * DAY).lines
    assert line.last is not None
    assert _report(bridge, later=100 * DAY, window=180).lines == []


def test_the_dates_of_what_was_sent_say_only_the_game(tmp_path: Path) -> None:
    history = History(tmp_path / "activity.sqlite3")
    since, taken = history.taken()
    assert since is not None and taken == {}
    history.sent_title(GAME)
    history.close()
    again = History(tmp_path / "activity.sqlite3")
    assert again.taken()[0] == since and list(again.taken()[1]) == [GAME]


def test_a_line_kept_aside_stays_aside_until_proposed_again(tmp_path: Path) -> None:
    bridge, _ = _bridge(tmp_path, FILES)
    old = next(x for x in _report(bridge).lines if x.kind == "old_update")
    bridge.cleanup_kept.put(old.key)
    report = _report(bridge)
    assert [x.kind for x in report.aside] == ["old_update"] and "old_update" not in [x.kind for x in report.lines]
    assert cleanup.Kept(tmp_path / "state" / "cleanup.json").has(old.key)
    bridge.cleanup_kept.remove(old.key)
    assert _report(bridge).aside == []


@pytest.mark.parametrize("text", ['{"schema": 2, "kept": []}', "{", '{"kept": []}', "[]"])
def test_a_newer_or_damaged_list_is_absent_and_never_written_over(tmp_path: Path, text: str) -> None:
    path = tmp_path / "cleanup.json"
    path.write_text(text)
    kept = cleanup.Kept(path)
    with pytest.raises(OSError):
        kept.put(("title", GAME, ""))
    assert path.read_text() == text


def test_what_this_version_does_not_know_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "cleanup.json"
    path.write_text('{"schema": 1, "later": 1, "kept": [{"kind": "title", "title_id": "A", "why": "x"}]}')
    cleanup.Kept(path).put(("file", "games", "a.nsp"))
    assert '"later": 1' in path.read_text() and '"why": "x"' in path.read_text()


def test_the_page_its_exports_and_who_may_read_it(tmp_path: Path) -> None:
    games = tmp_path / "games"
    for name, data in FILES.items():
        (games / name).parent.mkdir(parents=True, exist_ok=True)
        (games / name).write_bytes(data)
    path = tmp_path / "c.toml"
    save(path, Config(uid=new_uid(), sources=[FolderSource("games", games)], atlas=False))
    app = make_app(load(path), tmp_path / "state", run=False, config_path=path)
    client = _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False))
    for _ in range(3):
        app.state.runtime.cycle()
    page = client.get("/admin/library/cleanup")
    assert page.status_code == 200 and "v65536].nsp" in page.text and "Old update or DLC" in page.text
    assert "has to count for 30 days" in page.text
    paths = client.get("/admin/library/cleanup/export?format=txt&kind=old_update")
    assert paths.text == f"{games / f'Moss [{UPDATE}][v65536].nsp'}\n"
    rows = client.get("/admin/library/cleanup/export?format=csv").text.splitlines()
    assert rows[0] == "finding,title_id,title,path,size,stays,last_download" and len(rows) == 4
    form = {"csrf": _csrf(page.text), "kind": "file", "first": "games", "path": f"Moss [{UPDATE}][v65536].nsp"}
    assert client.post("/admin/library/cleanup/keep", data=form).status_code == 303
    assert "Kept aside" in client.get("/admin/library/cleanup").text
    assert client.post("/admin/library/cleanup/propose", data=form).status_code == 303
    assert client.post("/admin/library/cleanup/keep", data={**form, "csrf": "no"}).status_code == 403
    other = TestClient(app, client=("127.0.0.1", 50001), follow_redirects=False)
    _colleague(app, "watcher", role="observer")
    other.post("/admin/login", data={"name": "watcher", "password": PASSWORD})
    assert other.get("/admin/library").status_code == 200
    assert other.get("/admin/library/cleanup").status_code == 403
    assert other.get("/admin/library/cleanup/export").status_code == 403


@pytest.mark.parametrize("who", ["device:d_1", "addr:192.168.1.9"])
def test_a_file_sent_dates_its_game(tmp_path: Path, who: str) -> None:
    games = tmp_path / "games"
    games.mkdir()
    (games / f"Moss [{GAME}][v0].nsp").write_bytes(b"base")
    path = tmp_path / "c.toml"
    save(path, Config(uid=new_uid(), sources=[FolderSource("games", games)], atlas=False))
    app = make_app(load(path), tmp_path / "state", run=False, config_path=path)
    runtime = app.state.runtime
    for _ in range(3):
        runtime.cycle()
    (file,) = [a.file for a in runtime.projection.library.apps()]
    sent = Transfer(1, "192.168.1.9", "GET", file, time.monotonic(), key=who, status=206, sent=4)
    runtime.traffic.ended(sent)
    assert list(runtime.history.taken()[1]) == [GAME]
