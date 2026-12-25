# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The chunk indexes of the files (SPEC.md § 22): made as files are hashed, and later for those already hashed."""

from __future__ import annotations

import hashlib
import random
import shutil
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern import chunks as sdk
from lantern._generated.models import ChunksRef
from lantern.models import Homebrew
from lantern.server.file_index import Row
from lantern.server.files import FileRef
from lantern.server.library import make_package
from lantern.uid import new_uid

from lantern_bridge import chunk_reader, game_cache, metrics
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource
from lantern_bridge.game_cache import GameCache, Pieces, index_document
from lantern_bridge.runtime import Runtime
from lantern_bridge.traffic import Traffic

PIECE = 64 << 10
GAME = random.Random(1).randbytes(5 * PIECE + 777)
UPDATE = random.Random(2).randbytes(3 * PIECE)
SMALL = b"a small one" * 100
API = "/api/lantern/v1"


@pytest.fixture(autouse=True)
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pieces of 64 KiB, so that a small file has several, and no rest between them."""
    monkeypatch.setattr(game_cache, "PIECE", PIECE)
    monkeypatch.setattr(chunk_reader, "REST", 0.0)
    monkeypatch.setattr(chunk_reader, "REST_SENDING", 0.0)
    space = SimpleNamespace(total=1 << 40, used=1 << 39, free=1 << 39)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: space)


@pytest.fixture
def games(tmp_path: Path) -> Path:
    root = tmp_path / "games"
    root.mkdir()
    (root / "Dune Moss [0100ABCD00010000][v0].nsp").write_bytes(GAME)
    (root / "Dune Moss [0100ABCD00010800][v65536].nsp").write_bytes(UPDATE)
    (root / "Dune Moss [0100ABCD00011001][v0].nsp").write_bytes(SMALL)
    return root


class Bridge:
    def __init__(self, tmp_path: Path, *, slow: bool = False) -> None:
        source = FolderSource("games", tmp_path / "games", slow=slow)
        self.app = make_app(Config(uid=new_uid(), sources=[source], public=True), tmp_path, run=False)
        self.runtime: Runtime = self.app.state.runtime
        self.cache: GameCache = self.app.state.cache
        self.client = TestClient(self.app)

    def apps(self) -> dict[str, dict[str, Any]]:
        return {a["app_id"]: a for a in self.client.get(f"{API}/apps?platform=switch").json()["items"]}

    def close(self) -> None:
        self.client.close()
        self.runtime.stop()
        self.cache.close()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digests(data: bytes) -> bytes:
    pieces = Pieces()
    pieces.update(data)
    return pieces.digests()


def _older(tmp_path: Path) -> None:
    """As an older bridge left it: the files are hashed, their pieces are not known."""
    bridge = Bridge(tmp_path)
    bridge.runtime.cycle()
    bridge.close()
    db = sqlite3.connect(tmp_path / "cache.sqlite3")
    db.executescript("DELETE FROM pieces; DROP TABLE indexes;")
    db.close()


@pytest.fixture
def older(tmp_path: Path, games: Path) -> Iterator[Bridge]:
    _older(tmp_path)
    bridge = Bridge(tmp_path)
    bridge.runtime.cycle()
    yield bridge
    bridge.close()


def _read_all(bridge: Bridge) -> list[str]:
    done = []
    while (row := bridge.runtime.chunk_reader.next()) is not None:
        assert bridge.runtime.chunk_reader.read(row, threading.Event())
        done.append(row.path)
    return done


def test_the_document_is_the_one_the_sdk_makes() -> None:
    for data in (GAME, UPDATE, SMALL):
        assert index_document(_sha(data), len(data), _digests(data)) == sdk.build_index(data, PIECE, sdk.FIXED)[1]


def test_a_new_file_is_listed_with_its_index(tmp_path: Path, games: Path) -> None:
    bridge = Bridge(tmp_path)
    bridge.runtime.cycle()
    assert bridge.client.get("/.well-known/lantern").json()["features"]["deltas"] == 1
    apps = bridge.apps()
    for app_id, data in (("0100ABCD00010000", GAME), ("0100ABCD00010800", UPDATE)):
        said = apps[app_id]["chunks"]
        answer = bridge.client.get(said["url"])
        assert answer.status_code == 200 and "immutable" in answer.headers["cache-control"]
        index = sdk.read_index(answer.content, sha256=_sha(data), size=len(data), ref=ChunksRef(**said))
        assert (index.alg, index.chunker_size) == (sdk.FIXED, PIECE)
        assert b"".join(sdk.checked(index, [bridge.client.get(apps[app_id]["file"]).content])) == data
    assert "chunks" not in apps["0100ABCD00011001"]  # one piece says no more than its SHA-256
    assert bridge.client.get(f"{API}/chunks/sha256/{_sha(b'nothing')}").status_code == 404
    bridge.close()


def test_a_package_cut_in_parts_has_the_index_of_the_whole(tmp_path: Path) -> None:
    root = tmp_path / "games"
    root.mkdir()
    for n, at in enumerate(range(0, len(GAME), 100_000)):
        (root / f"Dune Moss [0100ABCD00010000][v0].nsp.{n:02d}").write_bytes(GAME[at : at + 100_000])
    _older(tmp_path)
    bridge = Bridge(tmp_path)
    bridge.runtime.cycle()
    assert len(_read_all(bridge)) == 1
    raw = bridge.cache.chunk_index(_sha(GAME))
    assert raw == sdk.build_index(GAME, PIECE, sdk.FIXED)[1]
    bridge.close()


def test_the_files_of_an_older_bridge_are_read_again_and_announced_as_one_change(older: Bridge) -> None:
    before = older.apps()
    assert not any("chunks" in app for app in before.values())
    since = older.client.get(f"{API}/changes").json()["since"]
    reader = older.runtime.chunk_reader
    assert reader.standing() == (0, 2, len(GAME) + len(UPDATE), 0)
    assert 'chunk_indexes{state="reading"} 2' in metrics.render(older.runtime)

    row = reader.next()
    assert row is not None and row.size == len(UPDATE)  # the smallest first
    assert reader.read(row, threading.Event())
    assert reader.say(finished=False) == 0  # not one by one
    assert older.client.get(f"{API}/changes?since={since}").json()["added"] == []

    assert len(_read_all(older)) == 1
    seen: list[object] = []
    older.runtime.projection.library.subscribe(seen.append)
    assert reader.say(finished=True) == 2 and len(seen) == 1
    after = older.apps()
    changes = older.client.get(f"{API}/changes?since={since}").json()
    assert {a["app_id"] for a in changes["added"]} == {"0100ABCD00010000", "0100ABCD00010800"}
    assert not changes["removed"]
    for app_id, app in after.items():  # a download under way goes on: nothing else moved
        assert {k: v for k, v in app.items() if k != "chunks"} == before[app_id]
    assert older.client.get(after["0100ABCD00010000"]["chunks"]["url"]).status_code == 200
    assert reader.say(finished=True) == 0


def test_a_day_later_what_is_known_is_said_even_if_the_rest_is_not(older: Bridge) -> None:
    reader = older.runtime.chunk_reader
    row = reader.next()
    assert row is not None and reader.read(row, threading.Event())
    reader._began -= chunk_reader.SAID_MEANWHILE
    assert reader.say(finished=False) == 1


def test_a_bridge_that_starts_again_goes_on_with_the_next_file(tmp_path: Path, games: Path) -> None:
    _older(tmp_path)
    first = Bridge(tmp_path)
    first.runtime.cycle()
    row = first.runtime.chunk_reader.next()
    assert row is not None and first.runtime.chunk_reader.read(row, threading.Event())
    first.close()

    again = Bridge(tmp_path)
    again.runtime.cycle()
    assert "chunks" in again.apps()["0100ABCD00010800"]  # said at once: everything is new to the consoles
    (left,) = _read_all(again)
    assert "v0" in left
    again.close()


def test_nothing_is_read_at_a_slow_folder_until_the_cache_has_the_file(tmp_path: Path, games: Path) -> None:
    _older(tmp_path)
    bridge = Bridge(tmp_path, slow=True)
    bridge.runtime.cycle()
    reader = bridge.runtime.chunk_reader
    assert reader.next() is None and reader.standing() == (0, 0, 0, 2)
    assert bridge.client.get(bridge.apps()["0100ABCD00010000"]["file"]).content == GAME
    bridge.cache.prove()  # the file it kept is read, not the folder
    assert bridge.cache.knows(_sha(GAME))
    assert reader.say(finished=True) == 1 and "chunks" in bridge.apps()["0100ABCD00010000"]
    bridge.close()


def test_a_file_that_is_not_what_its_hash_says_is_hashed_again(older: Bridge) -> None:
    row = older.runtime.chunk_reader.next()
    assert row is not None and row.sha256 is not None
    assert older.runtime.index.rehash_files([(row.source, row.path)]) == 1
    wrong = Row(row.source, row.path, row.size, row.mtime_ns, _sha(b"another"))
    older.runtime.index.set_hash(wrong, _sha(b"another"))
    assert not older.runtime.chunk_reader.read(wrong, threading.Event())
    assert not older.cache.knows(_sha(b"another"))
    assert [r.path for r in older.runtime.index.pending()] == [row.path]
    older.runtime.cycle()
    assert older.runtime.chunk_reader.say(finished=True) == 1 and "chunks" in older.apps()["0100ABCD00010800"]


def test_a_file_that_changed_or_went_is_left_to_the_next_scan(older: Bridge, games: Path) -> None:
    reader = older.runtime.chunk_reader
    row = reader.next()
    assert row is not None
    (games / row.path).unlink()
    assert not reader.read(row, threading.Event())
    other = reader.next()
    assert other is not None and other.path != row.path  # the others do not wait for it


def test_the_disk_is_left_alone_between_two_pieces(older: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    """It rests after each piece, longer while a file is sent, and lets new files be hashed first."""
    monkeypatch.setattr(chunk_reader, "REST", 1.0)
    monkeypatch.setattr(chunk_reader, "REST_SENDING", 9.0)
    clock = iter(range(1000))
    monkeypatch.setattr("lantern_bridge.chunk_reader.time.monotonic", lambda: float(next(clock)))
    rests: list[float] = []

    class Stop(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            rests.append(timeout or 0.0)
            older.runtime.hashing = False
            return False

    reader = older.runtime.chunk_reader
    row = reader.next()
    assert row is not None
    monkeypatch.setattr(Traffic, "sending", lambda _self: 0)
    older.runtime.hashing = True
    assert reader.read(row, Stop())
    assert rests == [1.0, 1.0, 1.0, 1.0]  # once for the hashing, then after each of the three pieces
    rests.clear()
    monkeypatch.setattr(Traffic, "sending", lambda _self: 1)
    assert reader.read(row, Stop()) and rests == [9.0, 9.0, 9.0]


def test_by_itself_it_reads_everything_then_says_it(older: Bridge) -> None:
    stop = threading.Event()
    older.runtime.projection.library.subscribe(lambda _: stop.set())
    thread = threading.Thread(target=older.runtime.chunk_reader.run, args=(stop,))
    thread.start()
    thread.join(20)
    assert stop.is_set() and not thread.is_alive()
    assert sum("chunks" in app for app in older.apps().values()) == 2


def test_it_stops_in_the_middle_of_a_file(older: Bridge) -> None:
    row, stop = older.runtime.chunk_reader.next(), threading.Event()
    assert row is not None
    stop.set()
    assert not older.runtime.chunk_reader.read(row, stop) and older.runtime.chunk_reader.next() == row


def test_a_homebrew_has_its_index_too(tmp_path: Path, games: Path) -> None:
    bridge = Bridge(tmp_path)
    file = tmp_path / "tool.nro"
    file.write_bytes(GAME)
    package, _ = make_package(GAME, "nro", platform="switch", homebrew_id="com.example.tool", file_name="tool.nro")
    doc: dict[str, Any] = {
        "id": "com.example.tool",
        "platform": "switch",
        "kind": "tool",
        "name": "Tool",
        "author": "Someone",
        "version": "1",
        "build": 1,
        "source": "https://github.com/someone/tool",
        "package": package.to_json(),
    }
    library = bridge.runtime.projection.library
    entry = library.add_homebrew(Homebrew.from_json(doc), {package.file: FileRef(str(file), len(GAME), _sha(GAME))})
    assert entry.package.chunks is not None
    bridge.cache._learned.clear()
    (games / "Dune Moss [0100ABCD00010000][v0].nsp").unlink()
    bridge.runtime.cycle()  # nothing but the homebrew has these bytes now, and its index stays
    assert bridge.client.get(entry.package.chunks.url).status_code == 200
    bridge.close()


def test_what_leaves_the_library_leaves_no_index(tmp_path: Path, games: Path) -> None:
    bridge = Bridge(tmp_path)
    bridge.runtime.cycle()
    (games / "Dune Moss [0100ABCD00010000][v0].nsp").unlink()
    bridge.runtime.cycle()
    assert bridge.cache.knows(_sha(GAME))  # just learned: its hash might only be on its way
    assert bridge.client.get(f"{API}/chunks/sha256/{_sha(GAME)}").status_code == 404
    bridge.cache._learned.clear()
    bridge.runtime.cycle()
    assert not bridge.cache.knows(_sha(GAME)) and bridge.cache.chunk_index(_sha(GAME)) is None
    assert len(bridge.cache._rows("SELECT sha256 FROM pieces")) == len(bridge.cache._rows("SELECT * FROM indexes")) == 2
    bridge.close()


def test_a_file_of_a_newer_bridge_is_left_as_it_is_and_nothing_is_said(tmp_path: Path, games: Path) -> None:
    db = sqlite3.connect(tmp_path / "cache.sqlite3")
    db.execute("PRAGMA user_version = 99")
    db.commit()
    db.close()
    bridge = Bridge(tmp_path)
    bridge.runtime.cycle()
    assert len(bridge.apps()) == 3 and not any("chunks" in app for app in bridge.apps().values())
    bridge.close()
    db = sqlite3.connect(tmp_path / "cache.sqlite3")
    assert db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone() == (0,)
    db.close()
