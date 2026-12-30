# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A folder of an S3, a WebDAV or an SFTP server as a source: nothing is read before somebody says so, what is read is
the version that was listed, a cut read goes on, and nothing is ever written there."""

from __future__ import annotations

import hashlib
import os
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from fake_stores import KEY_ID, PASSWORD, SECRET, USER, FakeSftp, FakeStore
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, ConfigError, S3Source, SftpSource, Source, WebDavSource, load, save
from lantern_bridge.runtime import Runtime
from lantern_bridge.sources import storage
from lantern_bridge.sources.tinfoil import Changed, Undecided, UpstreamError
from test_admin import _admin, _csrf

LOCAL = ("127.0.0.1",)
GAME = "Frost Garden #1 +é [0100ABCD00010000][v0].nsp"
DATA = os.urandom(5 << 20)


@pytest.fixture(autouse=True)
def _secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORE_SECRET", SECRET)
    monkeypatch.setenv("STORE_PASSWORD", PASSWORD)
    monkeypatch.setattr(storage, "RESUME", (0.0, 0.0, 0.0))


@pytest.fixture
def fake() -> object:
    store = FakeStore()
    store.folders |= {"/bucket/", "/games/", "/games/sub dir/"}
    for folder in ("/bucket/games", "/games"):
        store.files[f"{folder}/sub dir/{GAME}"] = DATA
        store.files[f"{folder}/.hidden [0100ABCD00020000][v0].nsp"] = b"hidden"
        store.files[f"{folder}/notes.txt"] = b"notes"
        store.files[f"{folder}/pack.zip"] = b"zip"
    yield store
    store.close()


def _source(fake: FakeStore, kind: str, **changes: object) -> Source:
    if kind == "s3":
        source: Source = S3Source(
            id="far", url=f"{fake.url}/bucket/games", user=KEY_ID, password_env="STORE_SECRET", agreed=LOCAL, read=True
        )
    else:
        source = WebDavSource(
            id="far", url=f"{fake.url}/games", user=USER, password_env="STORE_PASSWORD", agreed=LOCAL, read=True
        )
    return replace(source, **changes)  # type: ignore[arg-type]


def _runtime(tmp_path: Path, source: Source) -> Runtime:
    config = Config(uid=new_uid(), name="bridge", sources=[source], remote_rate=0, atlas=False)
    return Runtime(config, tmp_path / "state", MemoryLibrary())


def _read_list(runtime: Runtime) -> None:
    runtime._scan_shops()
    for _ in range(200):
        if not runtime._reading:
            break
        time.sleep(0.05)
    runtime._scan_shops()


def _bytes(runtime: Runtime, first: int = 0, length: int = len(DATA)) -> bytes:
    (row,) = runtime.index.rows("far")
    ref = runtime.projection._file(row, row.sha256 or "")
    assert ref is not None and ref.read is not None
    return b"".join(ref.read.read(first, length))  # type: ignore[attr-defined]


@pytest.mark.parametrize("kind", ["s3", "webdav"])
def test_the_files_are_listed_hashed_and_served_without_a_byte_written(
    fake: FakeStore, tmp_path: Path, kind: str
) -> None:
    before = dict(fake.files)
    runtime = _runtime(tmp_path, _source(fake, kind))
    _read_list(runtime)
    (row,) = runtime.index.rows("far")
    assert row.size == len(DATA) and row.path.endswith("#" + GAME.replace("#", "_"))
    assert [one.why for one in runtime.stats.left_out["far"]] == ["archive"]
    assert runtime.hash_remote()
    (row,) = runtime.index.rows("far")
    assert row.sha256 == hashlib.sha256(DATA).hexdigest()
    assert _bytes(runtime, 100, 1000) == DATA[100:1100]
    assert fake.files == before
    assert {method for method, _ in fake.calls} <= {"GET", "PROPFIND"}


@pytest.mark.parametrize("kind", ["s3", "webdav"])
def test_nothing_is_downloaded_before_somebody_says_so(fake: FakeStore, tmp_path: Path, kind: str) -> None:
    runtime = _runtime(tmp_path, _source(fake, kind, read=False))
    _read_list(runtime)
    assert runtime.waiting_files("far") == (1, len(DATA))
    assert not runtime.hash_remote() and not runtime.read_headers("far")
    assert not [path for method, path in fake.calls if method == "GET" and path.endswith(".nsp")]


@pytest.mark.parametrize("kind", ["s3", "webdav"])
def test_a_read_that_is_cut_goes_on_from_where_it_was(fake: FakeStore, tmp_path: Path, kind: str) -> None:
    runtime = _runtime(tmp_path, _source(fake, kind))
    _read_list(runtime)
    fake.cut = 2 << 20
    assert runtime.hash_remote()
    (row,) = runtime.index.rows("far")
    assert row.sha256 == hashlib.sha256(DATA).hexdigest()
    assert len([1 for method, path in fake.calls if method == "GET" and path.endswith(".nsp")]) == 2
    fake.cut = 1 << 20
    assert _bytes(runtime) == DATA


@pytest.mark.parametrize("kind", ["s3", "webdav"])
def test_a_file_replaced_on_the_storage_is_never_passed_on(fake: FakeStore, tmp_path: Path, kind: str) -> None:
    runtime = _runtime(tmp_path, _source(fake, kind))
    _read_list(runtime)
    assert runtime.hash_remote()
    (path,) = [p for p in fake.files if p.endswith(GAME) and p.startswith("/bucket" if kind == "s3" else "/games")]
    fake.files[path], fake.dated[path] = bytes(len(DATA)), 1_700_000_100  # the same size, another file
    with pytest.raises(Changed):
        _bytes(runtime, 0, 10)
    runtime.read_now("far")
    _read_list(runtime)
    (row,) = runtime.index.rows("far")
    assert row.sha256 is None  # hashed again before it is listed


def test_a_storage_that_goes_away_keeps_its_list(fake: FakeStore, tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _source(fake, "webdav"))
    _read_list(runtime)
    fake.folders.discard("/games/")  # a listing that fails says nothing of the files
    runtime.read_now("far")
    _read_list(runtime)
    assert len(runtime.index.rows("far")) == 1
    assert runtime.stats.sources["far"].error == storage.WHY["not_found"]


def test_an_address_of_the_house_and_an_unknown_key_wait_for_a_person(tmp_path: Path, fake: FakeStore) -> None:
    runtime = _runtime(tmp_path / "a", _source(fake, "s3", agreed=()))
    _read_list(runtime)
    assert runtime.stats.sources["far"].reachable is False
    assert runtime.shops["far"].trouble.seen == LOCAL  # type: ignore[attr-defined]
    server = FakeSftp(tmp_path / "files")
    try:
        (tmp_path / "files" / "games" / "deep").mkdir(parents=True)
        (tmp_path / "files" / "games" / "deep" / GAME).write_bytes(DATA)
        source = SftpSource(
            id="far", url=server.url + "/games", user=USER, password_env="STORE_PASSWORD", agreed=LOCAL, read=True
        )
        runtime = _runtime(tmp_path / "b", source)
        with pytest.raises(Undecided):
            list(runtime.shops["far"].scan())
        assert not server.tried_passwords  # nothing is sent to a key nobody compared
        runtime = _runtime(tmp_path / "c", replace(source, host_key=server.fingerprint))
        _read_list(runtime)
        assert runtime.hash_remote()
        assert _bytes(runtime, 3 << 20, 100) == DATA[3 << 20 : (3 << 20) + 100]
        (tmp_path / "files" / "games" / "deep" / GAME).write_bytes(b"short")
        with pytest.raises(UpstreamError):
            _bytes(runtime, 0, 10)
        for shop in runtime.shops.values():
            shop.close()
    finally:
        server.close()


def test_the_settings_are_written_back_and_refused_when_they_cannot_work(tmp_path: Path) -> None:
    sources: list[Source] = [
        S3Source(id="a", url="https://s3.example.org/bucket", user="k", password_env="E", region="eu-west-3"),
        WebDavSource(id="b", url="https://cloud.example.org/dav", agreed=LOCAL, read=True),
        SftpSource(id="c", url="sftp://nas.lan/games", user="u", key_file="/k", host_key="SHA256:x"),
    ]
    save(tmp_path / "config.toml", Config(uid=new_uid(), name="bridge", sources=sources))
    assert load(tmp_path / "config.toml").sources == sources
    for lines, words in [
        ('kind = "s3"\nurl = "https://h/b"', "access key id"),
        ('kind = "sftp"\nurl = "sftp://h/f"\nuser = "u"', "password_env"),
        ('kind = "webdav"\nurl = "https://u:p@h/f"', "no user or password"),
    ]:
        (tmp_path / "bad.toml").write_text(f'[[sources]]\nid = "x"\n{lines}\n')
        with pytest.raises(ConfigError, match=words):
            load(tmp_path / "bad.toml")


def test_the_pages_allow_the_address_then_the_reading(tmp_path: Path, fake: FakeStore) -> None:
    path = tmp_path / "config.toml"
    config = Config(uid=new_uid(), name="bridge", atlas=False, update_check=False, remote_rate=0)
    save(path, config)
    app = make_app(config, tmp_path / "state", run=False, config_path=path)
    client = _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False))

    def post(address: str, **fields: str) -> str:
        token = _csrf(client.get("/admin/sources").text)
        assert client.post(address, data={"csrf": token, **fields}).status_code < 400
        runtime = app.state.admin_pages.reloader.state.runtime
        _read_list(runtime)
        return str(client.get("/admin/sources").text)

    added = {"kind": "webdav", "where": f"{fake.url}/games", "id": "far", "user": USER}
    page = post("/admin/config/sources", **added, password_env="STORE_PASSWORD")
    assert "Allow this address" in page and PASSWORD not in page
    page = post("/admin/config/sources/far/agree", what="agreed", seen="127.0.0.1")
    assert "Read the files" in page
    (source,) = load(path).sources
    assert isinstance(source, WebDavSource) and source.agreed == LOCAL and not source.read
    page = post("/admin/config/sources/far/read", read="1")
    assert "Read the files" not in page
    assert app.state.admin_pages.reloader.state.runtime.hash_remote()
    assert load(path).sources[0].read  # type: ignore[union-attr]
