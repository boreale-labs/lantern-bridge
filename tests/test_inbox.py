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
from collections.abc import Callable
from pathlib import Path

import pytest
from lantern.uid import new_uid

from lantern_bridge import inbox
from lantern_bridge.__main__ import main
from lantern_bridge.config import Config, ConfigError, FolderSource, InboxPlan, load, parse_text, save
from test_nup import make_nup
from test_package import pfs0

GAME, UPDATE, DLC = "0100ABCD00010000", "0100ABCD00010800", "0100ABCD00011001"


def package(title: str = "Frost Garden", body: bytes = b"x" * 200) -> bytes:
    nacp = f"<Application><Title><Language>AmericanEnglish</Language><Name>{title}</Name></Title></Application>"
    return pfs0([("a" * 32 + ".nca", body), ("b" * 32 + ".nacp.xml", nacp.encode())])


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
    bench.drop(f"patch [{UPDATE}][v65536].nsp", pfs0([("d" * 32 + ".nca", b"u")]))
    bench.drop(f"extra [{DLC}][v0].nsp", pfs0([("e" * 32 + ".nca", b"d")]))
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


def test_the_bridge_files_an_arrival_and_lists_it(tmp_path: Path) -> None:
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
