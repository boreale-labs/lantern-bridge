# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The arrival folder: what is dropped there is filed or set aside, nothing is lost, and a filing can be taken back.
The packages and the games are made up."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from lantern.server.title_requests import StoredRequest
from lantern.uid import new_uid

from lantern_bridge import compress, content, hashing, history, hook_events, inbox
from lantern_bridge import package as pkg
from lantern_bridge.__main__ import main
from lantern_bridge.api import BASE
from lantern_bridge.api.rights import MEMBER_RIGHTS
from lantern_bridge.config import ApiPlan, Config, ConfigError, FolderSource, InboxPlan, load, parse_text, save
from lantern_bridge.notices import APP, OPERATOR, Reader
from test_account_pages import _bridge, _operator
from test_api_reading import _bearer, _client, _member
from test_nup import make_nup
from test_package import cartridge, pfs0

GAME, UPDATE, DLC = "0100ABCD00010000", "0100ABCD00010800", "0100ABCD00011001"


def package(title: str = "Frost Garden", body: bytes = b"x" * 200) -> bytes:
    nacp = f"<Application><Title><Language>AmericanEnglish</Language><Name>{title}</Name></Title></Application>"
    return pfs0([(nca(body), body), ("b" * 32 + ".nacp.xml", nacp.encode())])


def nca(body: bytes) -> str:
    """A NCA is named after its content."""
    return hashlib.sha256(body).hexdigest()[:32] + ".nca"


class Bench:
    """An arrival folder and a library on one volume, with a clock of its own."""

    def __init__(self, tmp_path: Path, **plan: object) -> None:
        self.arrival, self.games, self.state = (tmp_path / n for n in ("arrival", "games", "state"))
        for folder in (self.arrival, self.games, self.state):
            folder.mkdir()
        self.now = 1000.0
        self.told: list[tuple[str, str, str, str]] = []
        self.library: list[inbox.Known] = []
        self.paused = False
        self.engine = self.make(**plan)

    def make(self, **plan: object) -> inbox.Inbox:
        return inbox.Inbox(
            InboxPlan(self.arrival, "games", **plan),  # type: ignore[arg-type]
            self.games,
            self.state,
            known=lambda: self.library,
            paused=lambda: self.paused,
            tell=lambda *line: self.told.append(line),
            clock=lambda: self.now,
        )

    def drop(self, name: str, data: bytes) -> Path:
        file = self.arrival / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return file

    def settle(self, seconds: float = 121) -> int:
        """A pass that sees what is there, then one `seconds` later."""
        moved = self.engine.step()
        self.now += seconds
        return moved + self.engine.step()

    def lines(self) -> list[inbox.Filed]:
        assert self.engine.journal is not None
        return self.engine.journal.lines()

    def held(self) -> dict[str, bytes]:
        """Every file of the two folders, so that a test can say nothing was lost."""
        return {
            f"{root.name}/{p.relative_to(root).as_posix()}": p.read_bytes()
            for root in (self.arrival, self.games)
            for p in root.rglob("*")
            if p.is_file()
        }


FILED = f"games/Frost Garden/Frost Garden [{GAME}][v0].nsp"


def test_a_file_that_stopped_changing_is_named_and_filed(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data = package()
    bench.drop(f"dump [{GAME}].nsp", data)
    assert bench.engine.step() == 0
    bench.now += 60
    assert bench.engine.step() == 0
    bench.now += 61
    assert bench.engine.step() == 1
    assert bench.held() == {FILED: data}
    line = bench.lines()[0]
    assert (line.kind, line.state, line.title_id) == ("filed", "done", GAME)
    assert bench.told == [("inbox_filed", GAME, "", "")]


def test_a_file_that_still_grows_waits(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data = package()
    file = bench.drop(f"a [{GAME}].nsp", data[:-50])
    bench.engine.step()
    bench.now += 100
    file.write_bytes(data[:-20])
    bench.engine.step()
    bench.now += 100
    file.write_bytes(data)
    bench.engine.step()
    bench.now += 100
    assert bench.engine.step() == 0
    bench.now += 30
    assert bench.engine.step() == 1
    assert bench.held() == {FILED: data}


def test_a_package_cut_short_waits_an_hour_then_is_set_aside(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    cut = package()[:-50]
    bench.drop(f"a [{GAME}].nsp", cut)
    assert bench.settle() == 0
    bench.now += 3600
    assert bench.engine.step() == 1
    assert bench.held() == {f"arrival/_a-voir/a [{GAME}].nsp": cut}
    assert bench.lines()[0].reason == "incomplete"


@pytest.mark.parametrize(
    "name", ["a.nsp.part", "a.tmp", "a.filepart", "a.crdownload", "a.nsp~", ".hidden.nsp", "Thumbs.db",
             "@eaDir/a.jpg", "#recycle/old.nsp", ".git/x"]
)  # fmt: skip
def test_a_copy_under_way_and_what_a_system_leaves_are_not_touched(tmp_path: Path, name: str) -> None:
    bench = Bench(tmp_path)
    bench.drop(name, b"half")
    assert bench.settle(10_000) == 0
    assert bench.held() == {f"arrival/{name}": b"half"}


def test_what_is_not_a_package_or_says_nothing_is_set_aside_and_can_come_back(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.drop("notes.txt", b"hello")
    bench.drop("sub/mystery.nsp", pfs0([("c" * 32 + ".nca", b"y")]))
    assert bench.settle() == 2
    assert sorted(bench.held()) == ["arrival/_a-voir/notes.txt", "arrival/_a-voir/sub/mystery.nsp"]
    assert {line.reason for line in bench.lines()} == {"not_a_package", "unknown"}
    bench.drop("notes.txt", b"another")  # the same name again: both stay
    assert bench.settle() == 1
    assert bench.held()["arrival/_a-voir/2/notes.txt"] == b"another"


def test_the_same_file_and_another_of_the_version_are_set_aside(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data = package()
    bench.drop(f"one [{GAME}].nsp", data)
    assert bench.settle() == 1
    bench.drop(f"two [{GAME}].nsp", data)
    assert bench.settle() == 1
    assert bench.lines()[0].reason == "duplicate"
    assert bench.lines()[0].detail == str(bench.games.parent / FILED)
    bench.drop(f"three [{GAME}].nsz", package(body=b"z" * 90))
    assert bench.settle() == 1
    assert bench.lines()[0].reason == "same_version"
    assert len(bench.held()) == 3


def test_a_file_the_library_has_without_its_hash_yet_is_compared(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data = package()
    there = bench.games / "old name.nsp"
    there.write_bytes(data)
    bench.library = [inbox.Known(there, len(data))]
    bench.drop(f"a [{GAME}].nsp", data)
    assert bench.settle() == 1
    assert bench.lines()[0].reason == "duplicate"


def test_a_name_already_taken_is_never_written_over(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    place = bench.games.parent / FILED
    place.parent.mkdir()
    place.write_bytes(b"something else")
    bench.drop(f"a [{GAME}].nsp", package())
    assert bench.settle() == 1
    assert bench.lines()[0].reason == "name_taken"
    assert place.read_bytes() == b"something else"


def test_an_update_and_a_dlc_join_their_game(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.drop(f"a [{GAME}].nsp", package())
    assert bench.settle() == 1
    bench.drop(f"patch [{UPDATE}][v65536].nsp", pfs0([(nca(b"u"), b"u")]))
    bench.drop(f"extra [{DLC}][v0].nsp", pfs0([(nca(b"d"), b"d")]))
    assert bench.settle() == 2
    assert sorted(p.name for p in (bench.games / "Frost Garden").iterdir()) == [
        f"Frost Garden [{GAME}][v0].nsp",
        f"Frost Garden [{UPDATE}][v65536].nsp",
        f"Frost Garden [{DLC}][v0].nsp",
    ]


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ('Frost: <Garden>? | "II" [x]', "Frost Garden II x"),
        ("../../etc/passwd", "etc passwd"),
        ("CON", "_CON"),
        ("...", ""),
        ("é" * 200, "é" * 50),
    ],
)
def test_a_hostile_name_stays_inside_the_library(given: str, kept: str) -> None:
    assert inbox.safe_name(given) == kept


@pytest.mark.parametrize(
    ("parts", "placed"),
    [
        (["g [ID].nsp.00", "g [ID].nsp.01"], ["G.nsp.00", "G.nsp.01"]),
        (["g [ID].nsp/00", "g [ID].nsp/01"], ["G.nsp/00", "G.nsp/01"]),
        (["g [ID].ns0", "g [ID].ns1"], ["G.ns0", "G.ns1"]),
    ],
)
def test_the_parts_of_a_package_move_together(tmp_path: Path, parts: list[str], placed: list[str]) -> None:
    bench = Bench(tmp_path)
    data = package()
    for name, piece in zip(parts, (data[:100], data[100:]), strict=True):
        bench.drop(name.replace("ID", GAME), piece)
    assert bench.settle() == 1
    stem = f"games/Frost Garden/Frost Garden [{GAME}][v0]"
    assert bench.held() == {f"{stem}{p[1:]}": piece for p, piece in zip(placed, (data[:100], data[100:]), strict=True)}


def test_a_part_missing_waits(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.drop(f"g [{GAME}].nsp.01", b"tail")
    assert bench.settle() == 0


def test_a_nup_keeps_its_name(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.drop("Old Fort.nup", make_nup([(0x0100AAAA00000000, 0, 0)]))
    assert bench.settle() == 1
    assert [p.name for p in bench.games.rglob("*.nup")] == ["Old Fort.nup"]


def test_a_filing_is_taken_back_into_the_aside_folder(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data = package()
    bench.drop(f"a [{GAME}].nsp", data)
    bench.settle()
    done = bench.engine.undo(bench.lines()[0].id, "me")
    assert done.state == "undone"
    assert bench.held() == {f"arrival/_a-voir/a [{GAME}].nsp": data}
    assert bench.told[-1] == ("inbox_undone", GAME, "", "me")
    assert bench.settle(10_000) == 0  # it does not leave again
    with pytest.raises(inbox.InboxError):
        bench.engine.undo(done.id)


@pytest.mark.parametrize("what", ["moved", "changed", "taken", "maintenance"])
def test_an_undo_that_is_not_safe_is_refused(tmp_path: Path, what: str) -> None:
    bench = Bench(tmp_path)
    bench.drop(f"a [{GAME}].nsp", package())
    bench.settle()
    placed = bench.games.parent / FILED
    if what == "moved":
        placed.rename(placed.with_name("other.nsp"))
    elif what == "changed":
        placed.write_bytes(b"new")
    elif what == "taken":
        bench.drop(f"_a-voir/a [{GAME}].nsp", b"mine")
    else:
        bench.paused = True
    before = bench.held()
    with pytest.raises(inbox.InboxError):
        bench.engine.undo(bench.lines()[0].id)
    assert bench.held() == before


def test_nothing_moves_during_a_maintenance(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.paused = True
    bench.drop(f"a [{GAME}].nsp", package())
    assert bench.settle(10_000) == 0


def _other_volume(monkeypatch: pytest.MonkeyPatch, bench: Bench) -> None:
    """The library on another volume: no link nor rename crosses."""
    link, rename = os.link, os.rename

    def crossing(source: object, target: object) -> bool:
        return Path(str(source)).is_relative_to(bench.arrival) != Path(str(target)).is_relative_to(bench.arrival)

    def refuse(kept: Callable[..., None]) -> Callable[..., None]:
        def call(source: object, target: object, **kwargs: object) -> None:
            if crossing(source, target):
                raise OSError(errno.EXDEV, "other volume")
            kept(source, target, **kwargs)

        return call

    monkeypatch.setattr(os, "link", refuse(link))
    monkeypatch.setattr(os, "rename", refuse(rename))


def test_across_volumes_the_file_is_copied_compared_then_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = Bench(tmp_path)
    _other_volume(monkeypatch, bench)
    data = package()
    file = bench.drop(f"a [{GAME}].nsp", data)
    os.utime(file, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    assert bench.settle() == 1
    assert bench.held() == {FILED: data}
    assert (bench.games.parent / FILED).stat().st_mtime_ns == 1_600_000_000_000_000_000
    assert not (bench.games / inbox.WORK).exists()
    bench.engine.undo(bench.lines()[0].id)
    assert bench.held() == {f"arrival/_a-voir/a [{GAME}].nsp": data}


@pytest.mark.parametrize("cut", ["copying", "copied", "renamed"])
def test_a_stop_in_the_middle_of_a_move_is_finished_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    bench = Bench(tmp_path)
    _other_volume(monkeypatch, bench)
    data = package()
    original = bench.drop(f"a [{GAME}].nsp", data)

    class Power(BaseException):
        pass

    def stop(*_args: object, **_kwargs: object) -> None:
        raise Power

    with monkeypatch.context() as during:
        if cut == "copying":
            during.setattr(os, "fsync", stop)
        elif cut == "copied":
            during.setattr(os, "utime", stop)
        else:
            unlink = Path.unlink
            during.setattr(
                Path, "unlink", lambda self, **kw: stop() if self == original else unlink(self, **kw)
            )  # fmt: skip
        bench.engine.step()
        bench.now += 121
        with pytest.raises(Power):
            bench.engine.step()
    assert original.read_bytes() == data  # whatever happened, it is whole somewhere
    bench.engine.close()
    bench.engine = bench.make()
    bench.engine.step()
    assert bench.held() == {FILED: data}
    assert bench.lines()[0].state == "done"


def test_a_copy_that_does_not_match_leaves_the_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = Bench(tmp_path)
    _other_volume(monkeypatch, bench)
    data = package()
    bench.drop(f"a [{GAME}].nsp", data)
    digest = inbox._digest

    def spoiled(path: Path, *args: object) -> str:
        return "0" * 64 if path.suffix == ".part" else digest(path, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(inbox, "_digest", spoiled)
    assert bench.settle() == 0
    assert bench.held() == {f"arrival/a [{GAME}].nsp": data}
    assert bench.lines()[0].state == "failed"


def test_a_full_destination_leaves_the_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = Bench(tmp_path)
    _other_volume(monkeypatch, bench)
    bench.drop(f"a [{GAME}].nsp", package())
    monkeypatch.setattr("shutil.disk_usage", lambda _path: type("Room", (), {"free": 0})())
    assert bench.settle() == 0
    assert list(bench.held()) == [f"arrival/a [{GAME}].nsp"]


def test_links_are_not_followed(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    outside = tmp_path / "outside.nsp"
    outside.write_bytes(package())
    try:
        (bench.arrival / f"a [{GAME}].nsp").symlink_to(outside)
    except OSError:
        pytest.skip("no symbolic links here")
    assert bench.settle(10_000) == 0
    assert outside.exists()


def test_an_unmounted_destination_is_not_filled(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.library = [inbox.Known(bench.games / "gone.nsp", 1)]
    bench.drop(f"a [{GAME}].nsp", package())
    assert bench.settle() == 0
    assert "empty" in bench.engine.problem


# The journal.


def test_a_newer_journal_is_left_alone_and_nothing_moves(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    file = bench.state / inbox.JOURNAL
    with sqlite3.connect(file) as db:
        db.execute("PRAGMA user_version = 2")
        db.execute("CREATE TABLE later (x)")
    db.close()
    before = file.read_bytes()
    bench.drop(f"a [{GAME}].nsp", package())
    assert bench.settle() == 0
    assert "newer" in bench.engine.problem
    assert file.read_bytes() == before


def test_columns_of_a_later_version_are_kept(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.engine.step()
    with sqlite3.connect(bench.state / inbox.JOURNAL) as db:
        db.execute("ALTER TABLE moves ADD COLUMN later TEXT DEFAULT 'kept'")
    db.close()
    bench.drop(f"a [{GAME}].nsp", package())
    assert bench.settle() == 1


# The settings and the command.


def _settings(tmp_path: Path, **table: object) -> str:
    games = tmp_path / "games"
    lines = [
        f'uid = "{new_uid()}"',
        "[[sources]]",
        'id = "games"',
        'kind = "folder"',
        f"path = {json.dumps(str(games))}",
        "writable = true",
        "[inbox]",
    ]
    values = {"path": str(tmp_path / "arrival"), "to": "games", **table}
    return "\n".join(lines + [f"{k} = {json.dumps(v)}" for k, v in values.items()])


def test_the_settings_are_off_by_default_and_written_back(tmp_path: Path) -> None:
    assert Config(uid="0" * 32).inbox is None
    config = parse_text(_settings(tmp_path, later="kept"))
    assert config.inbox == InboxPlan(tmp_path / "arrival", "games", extra={"later": "kept"})
    save(tmp_path / "config.toml", config)
    assert load(tmp_path / "config.toml").inbox == config.inbox


@pytest.mark.parametrize(
    "table",
    [
        {"to": "nowhere"},
        {"path": "relative"},
        {"wait": 5},
        {"template": "{name}.{ext}"},
        {"template": "../[{app_id}][v{version}].{ext}"},
        {"template": "{who}/[{app_id}][v{version}].{ext}"},
    ],
)
def test_settings_that_cannot_work_are_refused(tmp_path: Path, table: dict[str, object]) -> None:
    with pytest.raises(ConfigError):
        parse_text(_settings(tmp_path, **table))


@pytest.mark.parametrize("path", ["games", "games/in", "."])
def test_the_two_folders_cannot_contain_one_another(tmp_path: Path, path: str) -> None:
    with pytest.raises(ConfigError):
        parse_text(_settings(tmp_path, path=str(tmp_path / path)))


def test_the_folder_of_the_settings_is_never_emptied(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.engine = inbox.Inbox(InboxPlan(tmp_path, "games"), bench.games, bench.state)
    assert bench.engine.step() == 0
    assert bench.engine.problem


def test_the_command_says_what_it_would_do_and_undoes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from lantern.server.file_index import SqliteIndex

    state = tmp_path / "state"
    bench = Bench(tmp_path)
    (state / "config.toml").write_text(_settings(tmp_path), encoding="utf-8")
    SqliteIndex(state / "index.sqlite3").close()
    data = package()
    bench.drop(f"a [{GAME}].nsp", data)
    where = ["--config", str(state / "config.toml")]

    assert main(["inbox", "--dry-run", *where]) == 0
    assert "would wait" in capsys.readouterr().out  # its date is now
    os.utime(bench.arrival / f"a [{GAME}].nsp", (1, 1))
    assert main(["inbox", "--dry-run", *where]) == 0
    assert f"Frost Garden [{GAME}][v0].nsp" in capsys.readouterr().out
    assert bench.held() == {f"arrival/a [{GAME}].nsp": data}
    assert not (state / inbox.JOURNAL).exists()

    bench.settle()
    assert main(["inbox", "--json", *where]) == 0
    number = json.loads(capsys.readouterr().out)["moves"][0]["number"]
    assert main(["inbox", "undo", str(number), *where]) == 0
    assert bench.held() == {f"arrival/_a-voir/a [{GAME}].nsp": data}
    assert main(["inbox", *where]) == 0
    assert "undone" in capsys.readouterr().out
    assert main(["inbox", "undo", "99", *where]) == 1


def test_the_bridge_files_an_arrival_and_lists_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine wired to the running bridge: the index says what is there, and the next pass lists the game."""
    from lantern.server import MemoryLibrary

    from lantern_bridge.runtime import Runtime

    arrival, games = tmp_path / "arrival", tmp_path / "games"
    arrival.mkdir()
    games.mkdir()
    config = Config(
        uid="0" * 32,
        sources=[FolderSource("games", games, writable=True)],
        inbox=InboxPlan(arrival, "games"),
        atlas=False,
        update_check=False,
    )
    (tmp_path / "state").mkdir()
    runtime = Runtime(config, tmp_path / "state", MemoryLibrary())
    assert runtime.inbox is not None
    now = [0.0]
    runtime.inbox.clock = lambda: now[0]
    try:
        runtime.cycle()
        data = package()
        (arrival / f"a [{GAME}].nsp").write_bytes(data)
        runtime.inbox.step()
        now[0] = 121
        assert runtime.inbox.step() == 1
        monkeypatch.setattr(hashing, "read_all", lambda *_: pytest.fail("the filed file is read again"))
        runtime.cycle()
        rows = runtime.index.hashed("games")
        assert [r.sha256 for r in rows] == [hashlib.sha256(data).hexdigest()]
        assert [e.kind for e in runtime.history.events(kind="inbox_filed")] == ["inbox_filed"]
    finally:
        runtime.halt()
        runtime.close()


def test_a_cut_package_filed_a_moment_ago_is_known_as_a_whole(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data = package()
    bench.drop(f"a [{GAME}].nsp.00", data[:100])
    bench.drop(f"a [{GAME}].nsp.01", data[100:])
    assert bench.settle() == 1
    bench.drop(f"b [{GAME}].nsp", data)  # the same, in one piece, before the library read the first
    assert bench.settle() == 1
    assert bench.lines()[0].reason == "duplicate"


# -- the content --------------------------------------------------------------------------------------------


def damaged(title: str = "Frost Garden") -> bytes:
    """A package whose NCA is not what its name says."""
    data = package(title)
    at = data.index(b"x" * 200)
    return data[:at] + b"y" + data[at + 1 :]


def test_a_content_that_does_not_match_waits_then_is_set_aside(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bad = damaged()
    bench.drop(f"a [{GAME}].nsp", bad)
    assert bench.settle() == 0
    bench.now += 800
    assert bench.engine.step() == 1
    assert bench.held() == {f"arrival/_a-voir/a [{GAME}].nsp": bad}
    assert (bench.lines()[0].reason, bench.lines()[0].checked) == ("damaged", content.DAMAGED)


def test_a_mismatch_read_early_is_read_again_before_it_is_believed(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    file = bench.drop(f"a [{GAME}].nsp", damaged())
    assert bench.settle() == 0
    stamp = file.stat()
    file.write_bytes(package())  # the copy ends, under the size and date the file already had
    os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    bench.now += 800
    assert bench.engine.step() == 1
    assert bench.held() == {FILED: package()}
    assert bench.lines()[0].checked == content.CHECKED


def test_a_damaged_file_of_a_version_the_library_has_is_said_damaged(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    good = tmp_path / "games" / "there.nsp"
    good.write_bytes(package())
    bench.library = [inbox.Known(good, len(package()), None, ((GAME, 0),))]
    bench.drop(f"a [{GAME}].nsp", damaged())
    bench.settle()
    bench.now += 900
    bench.engine.step()
    assert bench.lines()[0].reason == "damaged"


@pytest.mark.parametrize("size", [1, 7, 100, 4096])
def test_ncas_are_hashed_whatever_the_size_of_the_reads(tmp_path: Path, size: int) -> None:
    one, two = b"1" * 301, b"2" * 77
    data = pfs0([(nca(one), one), ("note.txt", b"hello"), (nca(two), two)])
    file = tmp_path / "a.nsp"
    file.write_bytes(data)
    found = pkg.inspect(pkg.open_path(file))
    good, bad = content.NcaCheck(found), content.NcaCheck(found)
    for at in range(0, len(data), size):
        good.update(data[at : at + size])
        bad.update(data[at : at + size].replace(b"2", b"3"))
    assert good.verdict() == (content.CHECKED, "")
    assert bad.verdict() == (content.DAMAGED, nca(two))


def test_a_cartridge_is_checked_through_its_partitions(tmp_path: Path) -> None:
    body = b"n" * 500
    file = tmp_path / "a.xci"
    file.write_bytes(cartridge([("secure", [(nca(body), body)])]))
    check = content.NcaCheck(pkg.inspect(pkg.open_path(file)))
    check.update(file.read_bytes())
    assert check.verdict() == (content.CHECKED, "")


def test_a_cut_package_is_checked_end_to_end(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data = damaged()
    bench.drop(f"a [{GAME}].nsp.00", data[:150])
    bench.drop(f"a [{GAME}].nsp.01", data[150:])
    bench.settle()
    bench.now += 900
    bench.engine.step()
    assert bench.lines()[0].reason == "damaged"


def compressed() -> bytes:
    return pfs0([("c" * 32 + ".ncz", b"z" * 100), ("b" * 32 + ".cnmt.xml", b"<ContentMeta/>")])


#: A stand-in for ``nsz --verify``: what it answers is read from the file named beside the keys.
NSZ = """
import json, sys
from pathlib import Path
keys = Path(sys.argv[sys.argv.index("--keys") + 1])
answer = (keys / "answer").read_text()
errors = [] if answer == "good" else [{"message": answer}]
print(json.dumps({"type": "summary", "success": not errors, "errors": errors}))
sys.exit(1 if errors else 0)
"""


@pytest.mark.parametrize(
    ("answer", "keys", "checked", "reason"),
    [
        ("good", True, content.CHECKED, ""),
        ("nsz.Decompressor.VerificationException: hash mismatch", True, content.DAMAGED, "damaged"),
        ("a key is missing", True, content.STRUCTURE, ""),
        ("good", False, content.STRUCTURE, ""),
    ],
)
def test_a_compressed_package_is_verified_by_nsz_when_the_keys_are_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str, keys: bool, checked: str, reason: str
) -> None:
    tool = tmp_path / "nsz.py"
    tool.write_text(NSZ)
    monkeypatch.setattr(compress, "find_tool", lambda: str(tool))
    bench = Bench(tmp_path)
    (bench.state / "answer").write_text(answer)
    if keys:
        (bench.state / "prod.keys").write_text("made up")
    bench.drop(f"a [{GAME}].nsz", compressed())
    bench.settle()
    bench.now += 900
    bench.engine.step()
    line = bench.lines()[0]
    assert (line.checked, line.reason) == (checked, reason)


def test_a_journal_made_before_the_check_gains_the_column(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.drop(f"a [{GAME}].nsp", package())
    bench.settle()
    bench.engine.close()
    with sqlite3.connect(bench.state / inbox.JOURNAL) as db:
        db.execute("ALTER TABLE moves DROP COLUMN checked")
    old = inbox.Journal(bench.state / inbox.JOURNAL, write=False)
    assert old.lines()[0].checked == ""
    old.close()
    new = inbox.Journal(bench.state / inbox.JOURNAL)
    assert new.lines()[0].checked == ""
    new.close()


# -- what is told, and the API ------------------------------------------------------------------------------

#: The routes of the arrival folder that change something (test_api_people.py checks every address is in a table).
WRITES: dict[tuple[str, str], tuple[str, None]] = {("POST", "/library/inbox/{number}/undo"): ("inbox.undo", None)}


def _served(tmp_path: Path, **settings: object) -> Any:
    """A bridge with an arrival folder, and its engine on a clock of its own."""
    arrival, games = tmp_path / "arrival", tmp_path / "games"
    arrival.mkdir(exist_ok=True)
    games.mkdir(exist_ok=True)
    app = _bridge(
        tmp_path,
        sources=[FolderSource("games", games, writable=True)],
        inbox=InboxPlan(arrival, "games"),
        api=ApiPlan(True, True, tuple(MEMBER_RIGHTS)),
        **settings,
    )
    app.state.runtime.cycle(batch=50)
    return app


def _arrive(app: Any, files: dict[str, bytes]) -> None:
    engine = app.state.runtime.inbox
    now = [engine.clock()]
    engine.clock = lambda: now[0]
    for name, data in files.items():
        (engine.plan.path / name).write_bytes(data)
    engine.step()
    now[0] += 121
    assert engine.step() == len(files)


def test_many_files_that_come_together_are_one_notice_of_each_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _served(tmp_path)
    _operator(app)
    boss = Reader(OPERATOR, "boss", app.state.accounts.user("boss").created)
    notices = app.state.notices
    for key in ("inbox_filed", "inbox_aside"):
        notices.set(boss, key, APP, True)
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    _arrive(app, {f"a [{GAME}].nsp": package(), "note.txt": b"hello", "other.zip": b"PK"})
    said = app.state.runtime.inbox_said
    said()
    assert notices.store.lines(boss) == []  # more may still come
    clock[0] += 181
    said()
    lines = {line.subject: line for line in notices.store.lines(boss)}
    assert {key: line.count for key, line in lines.items()} == {"inbox_filed": 1, "inbox_aside": 2}
    assert lines["inbox_filed"].facts["games"] == GAME
    assert lines["inbox_aside"].facts["why"] == "not_a_package"
    said()
    assert len(notices.store.lines(boss)) == 2  # told once


def test_the_events_say_the_game_and_why_but_no_file(tmp_path: Path) -> None:
    line = history.Event(0.0, "inbox_aside", "", "not_a_package", "")
    assert hook_events.of_line(line) == ("inbox.set_aside", {"title_id": None, "why": "not_a_package"})
    filed = history.Event(0.0, "inbox_filed", GAME, "", "")
    assert hook_events.of_line(filed) == ("inbox.filed", {"title_id": GAME})


def test_the_api_lists_the_arrivals_and_undoes_a_filing(tmp_path: Path) -> None:
    app = _served(tmp_path)
    _arrive(app, {f"a [{GAME}].nsp": package(), "note.txt": b"hello"})
    (app.state.runtime.inbox.plan.path / "late.nsp.part").write_bytes(b"")
    client = _client(app)

    listed = client.get(f"{BASE}/library/inbox", headers=_bearer(app, "inbox.read"))
    assert listed.status_code == 200, listed.text
    moves = {move["kind"]: move for move in listed.json()["items"]}
    assert moves["filed"]["files"] == [f"a [{GAME}].nsp"]
    assert moves["aside"]["why"] == "not_a_package"
    assert str(tmp_path) not in listed.text

    number = moves["filed"]["number"]
    refused = client.post(f"{BASE}/library/inbox/{number}/undo", headers=_bearer(app, "inbox.read"))
    assert refused.status_code == 403
    assert client.get(f"{BASE}/library/inbox", headers=_member(app)).status_code == 403
    done = client.post(f"{BASE}/library/inbox/{number}/undo", headers=_bearer(app, "inbox.undo"))
    assert done.status_code == 200, done.text
    assert done.json()["move"]["state"] == "undone"
    again = client.post(f"{BASE}/library/inbox/{number}/undo", headers=_bearer(app, "inbox.undo"))
    assert again.status_code == 404


def test_the_api_says_when_there_is_no_arrival_folder(tmp_path: Path) -> None:
    app = _bridge(tmp_path, api=ApiPlan(True, True, ()))
    answer = _client(app).get(f"{BASE}/library/inbox", headers=_bearer(app, "inbox.read"))
    assert (answer.status_code, answer.json()["code"]) == (409, "turned_off")


def test_an_update_or_an_add_on_alone_leaves_the_request_open(tmp_path: Path) -> None:
    app = _served(tmp_path)
    runtime = app.state.runtime
    app.state.accounts.update_user("lea", scopes=("library", "requests"))
    runtime.asks.add(StoredRequest("r1", "lea", "switch", GAME, "open", "2026-12-20T10:00:00Z"))
    games = tmp_path / "games"

    for name in (f"Frost Garden [{UPDATE}][v65536].nsp", f"Frost Garden DLC [{DLC}][v0].nsp"):
        (games / name).write_bytes(name.encode())
    runtime._scanned_at = None
    runtime.cycle(batch=50)
    assert [r.status for r in runtime.requests.requests()] == ["open"]

    (games / f"Frost Garden [{GAME}][v0].nsp").write_bytes(b"base")
    runtime._scanned_at = None
    runtime.cycle(batch=50)
    assert [r.status for r in runtime.requests.requests()] == ["done"]


# -- what a person decides, on the page ----------------------------------------------------------------------


def test_a_damaged_file_is_filed_when_somebody_says_so(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bad = damaged()
    bench.drop(f"a [{GAME}].nsp", bad)
    bench.settle()
    bench.now += 800
    assert bench.engine.step() == 1
    bench.engine.retry(bench.lines()[0].id, "boss")
    assert bench.held() == {f"arrival/a [{GAME}].nsp": bad}
    assert bench.lines()[0].state == "returned"
    assert bench.settle(1) == 1
    assert bench.held() == {FILED: bad}
    assert (bench.lines()[0].kind, bench.lines()[0].checked) == ("filed", content.DAMAGED)


def test_an_unknown_file_is_filed_as_the_game_somebody_picks(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data = pfs0([("c" * 32 + ".nca", b"y")])
    bench.drop("mystery.nsp", data)
    assert bench.settle() == 1
    bench.engine.retry(bench.lines()[0].id, "boss", game=(GAME, 0, "Frost Garden"))
    bench.settle(1)
    if bench.lines()[0].reason == "damaged":  # its NCA is not named after its content
        bench.engine.retry(bench.lines()[0].id, "boss")
        bench.settle(1)
    assert bench.held() == {FILED: data}


def test_both_files_of_a_version_are_kept_under_two_names(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data, other = package(), package(body=b"z" * 90)
    bench.drop(f"one [{GAME}].nsp", data)
    bench.settle()
    bench.drop(f"two [{GAME}].nsp", other)
    bench.settle()
    assert bench.lines()[0].reason == "same_version"
    bench.engine.retry(bench.lines()[0].id, "boss")
    bench.settle(1)
    second = f"games/Frost Garden/Frost Garden (2) [{GAME}][v0].nsp"
    assert bench.held() == {FILED: data, second: other}


def test_a_filing_taken_back_can_be_filed_again(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    data = package()
    bench.drop(f"a [{GAME}].nsp", data)
    bench.settle()
    ident = bench.lines()[0].id
    bench.engine.undo(ident)
    assert [line.id for line in inbox.held(bench.lines())] == [ident]
    bench.engine.retry(ident)
    assert inbox.held(bench.lines()) == []
    assert bench.settle(1) == 1
    assert bench.held() == {FILED: data}


def test_a_retry_never_writes_over_and_leaves_what_changed(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.drop("notes.txt", b"hello")
    bench.settle()
    ident = bench.lines()[0].id
    bench.drop("notes.txt", b"newer")
    with pytest.raises(inbox.InboxError, match="already in the arrival folder"):
        bench.engine.retry(ident)
    (bench.arrival / "notes.txt").unlink()
    (bench.arrival / "_a-voir" / "notes.txt").write_bytes(b"changed")
    with pytest.raises(inbox.InboxError, match="changed"):
        bench.engine.retry(ident)
    assert bench.lines()[0].state == "done"


def test_in_ask_mode_nothing_moves_before_a_click(tmp_path: Path) -> None:
    bench = Bench(tmp_path, mode="ask")
    data = package()
    bench.drop(f"a [{GAME}].nsp", data)
    assert bench.settle() == 0
    decision = bench.engine.looked[f"a [{GAME}].nsp"]
    assert decision.action == "file"
    with pytest.raises(inbox.InboxError):
        bench.engine.approve(decision.unit.key, "1-1")
    bench.engine.approve(decision.unit.key, inbox.signature(decision.unit))
    assert bench.engine.step() == 1
    assert bench.held() == {FILED: data}


def test_the_mode_is_kept_in_the_settings(tmp_path: Path) -> None:
    uid = new_uid()
    folders: list[Any] = [FolderSource("games", tmp_path / "games", writable=True)]
    plan = InboxPlan(tmp_path / "arrival", "games", mode="ask")
    assert parse_text(Config(uid=uid, sources=folders, inbox=plan).to_toml()).inbox == plan
    with pytest.raises(ConfigError, match=r"inbox\.mode"):
        parse_text(Config(uid=uid, sources=folders, inbox=plan).to_toml().replace('"ask"', '"later"'))


def test_the_page_shows_what_came_and_takes_the_clicks(tmp_path: Path) -> None:
    app = _served(tmp_path)
    boss = _operator(app)
    _arrive(app, {f"a [{GAME}].nsp": package(), "notes.txt": b"hello"})
    page = boss.get("/admin/library/arrivals")
    assert page.status_code == 200
    assert "notes.txt" in page.text and "Frost Garden" in page.text and str(tmp_path) not in page.text
    lines = app.state.runtime.inbox.journal.lines()
    filed = next(x for x in lines if x.kind == "filed")
    csrf = page.text.split('name="csrf" value="')[1].split('"')[0]
    done = boss.post(f"/admin/library/arrivals/{filed.id}/undo", data={"csrf": csrf}, follow_redirects=False)
    assert done.status_code == 303
    assert app.state.runtime.arrivals_waiting() == (2, 0)
    back = boss.post(f"/admin/library/arrivals/{filed.id}/retry", data={"csrf": csrf}, follow_redirects=False)
    assert back.status_code == 303 and (tmp_path / "arrival" / f"a [{GAME}].nsp").is_file()
    assert boss.get(f"/admin/library/arrivals/{filed.id}/game", follow_redirects=False).status_code == 303
    aside = next(x for x in lines if x.kind == "aside")
    assert boss.get(f"/admin/library/arrivals/{aside.id}/game").status_code == 200


def test_the_settings_of_the_arrival_folder_are_saved(tmp_path: Path) -> None:
    app = _served(tmp_path)
    boss = _operator(app)
    page = boss.get("/admin/config/inbox")
    csrf = page.text.split('name="csrf" value="')[1].split('"')[0]
    form = {"csrf": csrf, "inbox": "on", "inbox_path": str(tmp_path / "arrival"), "inbox_to": "games"}
    form |= {"inbox_mode": "ask", "inbox_wait": "60", "inbox_template": "{name} [{app_id}][v{version}].{ext}"}
    assert boss.post("/admin/config/inbox", data=form, follow_redirects=False).status_code == 303
    saved = app.state.admin_pages.file().inbox
    assert saved is not None and (saved.mode, saved.wait) == ("ask", 60)
    wrong = boss.post("/admin/config/inbox", data={**form, "inbox_template": "{name}.{ext}"})
    assert wrong.status_code == 400 and "keep the id of the game" in wrong.text


def test_the_page_follows_the_folder_by_itself(tmp_path: Path) -> None:
    from lantern_bridge.admin import _FOLLOWED

    assert "/admin/library/arrivals" in _FOLLOWED
