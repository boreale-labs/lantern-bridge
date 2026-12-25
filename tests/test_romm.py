# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A RomM as a source: what it lists, what is left out and why, the relay, the settings and the pages."""

from __future__ import annotations

import hashlib
import logging
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from fake_romm import MOMENT, TOKEN, FakeRomm
from lantern_bridge import mqtt
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, ConfigError, FolderSource, RommSource, Source, TinfoilSource, load, save
from lantern_bridge.runtime import Runtime
from lantern_bridge.sources import romm
from lantern_bridge.sources.romm import Romm, modified, safe_path, too_old
from lantern_bridge.sources.tinfoil import LeftOut, Shop, UpstreamError
from test_admin import _admin, _csrf

BASE = "http://romm.test/"
BASE_GAME = "roms/switch/Frost Garden/Frost Garden [0100ABCD00010000][v0].nsp"
UPDATE = "roms/switch/Frost Garden/Frost Garden [0100ABCD00010800][v65536].nsp"
MOSS = "roms/switch/Moss Walk #1 & 100% [0100ABCD00020000][v0].xci"
CINDER = "roms/switch-2/Cinder Harbor [0400ABCD00070000][v0].nsp"
LIBRARY = {BASE_GAME: b"frost" * 400, UPDATE: b"update" * 300, MOSS: b"moss" * 500, CINDER: b"cinder" * 200}


def _romm(fake: FakeRomm, token: str | None = TOKEN) -> Romm:
    return Romm(BASE, token=token, client=fake.client())


def _runtime(tmp_path: Path, fake: FakeRomm, *more: Source) -> Runtime:
    config = Config(uid=new_uid(), sources=[RommSource("romm", BASE, token_env="ROMM_TOKEN"), *more], atlas=False)
    runtime = Runtime(config, tmp_path / "state", MemoryLibrary())
    runtime.shops["romm"] = _romm(fake)
    return runtime


# The list.


def test_the_switch_files_are_listed_by_their_path_with_their_date() -> None:
    fake = FakeRomm({**LIBRARY, "roms/snes/Old Game [0100ABCD00090000].nsp": b"x"})
    shop = _romm(fake)
    found = {e.path: e for e in shop.scan()}
    assert set(found) == set(LIBRARY)  # the other console's file is not asked for
    assert found[BASE_GAME].size == 2000 and found[BASE_GAME].mtime_ns == modified(MOMENT) > 0
    assert [found[p].priority for p in (BASE_GAME, UPDATE)] == [0, 1]
    assert shop.version == "5.5.2" and shop.outdated is False
    assert {item.name for item in shop.listing()} == {p.rsplit("/", 1)[-1] for p in LIBRARY}


def test_the_list_is_read_page_after_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(romm, "PAGE", 2)
    fake = FakeRomm({f"roms/switch/Game {n} [0100ABCD000{n}0000][v0].nsp": b"x" * n for n in range(1, 6)})
    assert len(list(_romm(fake).scan())) == 5
    assert [r.url.params["offset"] for r in fake.requests if r.url.path == "/api/roms"] == ["0", "2", "4"]


def test_what_is_left_out_is_said_with_the_reason() -> None:
    fake = FakeRomm(
        {
            **LIBRARY,
            "roms/switch/Paper Comet.nsp": b"p" * 7,
            "roms/switch/Tide/Tide [0100ABCD00050000][v0].nsp.00": b"t" * 10,
            "roms/switch/Tide/Tide [0100ABCD00050000][v0].nsp.01": b"t" * 4,
            "roms/switch/Tool [0100ABCD00040000].zip": b"z",
            "roms/switch/Tool.nro": b"n",
            "roms/switch/manual.pdf": b"m",
        }
    )
    fake.missing = {MOSS}
    shop = _romm(fake)
    assert {e.path for e in shop.scan()} == set(LIBRARY) - {MOSS}
    assert shop.left_out == [
        LeftOut(MOSS, 2000, "missing"),
        LeftOut("roms/switch/Tide/Tide [0100ABCD00050000][v0].nsp", 14, "parts"),
        LeftOut("roms/switch/Tool [0100ABCD00040000].zip", 1, "archive"),
        LeftOut("roms/switch/Tool.nro", 1, "homebrew"),
    ]
    assert [e.path for e in shop.unnamed] == ["roms/switch/Paper Comet.nsp"]  # its header may still say


def test_a_library_with_no_switch_platform_is_empty_not_an_error() -> None:
    fake = FakeRomm(LIBRARY)
    fake.platforms = [{"id": 3, "slug": "snes"}, {"id": "1", "slug": "switch"}, {"slug": "switch"}, "switch"]  # type: ignore[list-item]
    assert list(_romm(fake).scan()) == []
    assert all(r.url.path != "/api/roms" for r in fake.requests)


@pytest.mark.parametrize(
    "path", ["", "/roms/a.nsp", "roms/../a.nsp", "roms//a.nsp", "roms/a\n.nsp", "roms/a\\b.nsp", "x/" * 600, 3, None]
)
def test_a_path_that_would_leave_the_library_is_dropped(path: object) -> None:
    assert safe_path(path) is None


def test_dates_and_versions_are_read_with_care() -> None:
    assert modified("2026-01-01T00:00:00.000001+00:00") - modified("2026-01-01T00:00:00Z") == 1000
    assert modified("2026-01-01T01:00:00+01:00") == modified("2026-01-01T00:00:00")
    for odd in (None, 12, "soon", "1960-01-01T00:00:00Z", "9" * 90):
        assert modified(odd) == 0
    assert too_old("4.9.0") and too_old("v5.2") and not too_old("5.3.0") and not too_old("5.6.0-alpha.1")
    assert not too_old("development") and not too_old(None)


# A server that misbehaves.


def test_the_token_is_only_shown_to_a_romm_of_the_same_origin() -> None:
    seen: list[httpx.Request] = []

    def other(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"hello": "world"})

    shop = Romm(BASE, token=TOKEN, client=httpx.Client(transport=httpx.MockTransport(other)))
    with pytest.raises(UpstreamError, match="does not answer as a RomM"):
        list(shop.scan())
    assert len(seen) == 1 and "authorization" not in seen[0].headers

    fake, sent = FakeRomm(LIBRARY), []

    def away(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if request.url.path == "/api/roms":
            return httpx.Response(302, headers={"location": "http://evil.test/api/roms"})
        return fake.answer(request)

    shop = Romm(BASE, token=TOKEN, client=httpx.Client(transport=httpx.MockTransport(away)))
    with pytest.raises(UpstreamError, match="another origin"):
        list(shop.scan())
    assert {r.url.host for r in sent} == {"romm.test"}


def test_a_refused_token_says_what_to_do_and_never_what_it_is() -> None:
    fake = FakeRomm(LIBRARY)
    wrong = "rmm_" + "0" * 64
    for token, rights, words in (
        (None, fake.rights, "token_env"),
        (wrong, fake.rights, "expired or revoked"),
        (TOKEN, {"platforms.read"}, "roms.read and platforms.read"),
    ):
        fake.rights = set(rights)
        with pytest.raises(UpstreamError, match=words) as caught:
            list(_romm(fake, token).scan())
        assert "rmm_" not in str(caught.value)


@pytest.mark.parametrize(
    "answer",
    [
        b"not json",
        b"[]",
        b'{"items": 3, "total": 1}',
        b'{"items": [], "total": -1}',
        b'{"items": [], "total": true}',
        b'{"items": [], "total": 9000000}',
        b'{"items": [], "total": 5}',
        b'{"items": [3, 4], "total": 2}',
        b'{"items": [{"id": 1, "platform_id": 1}], "total": 1}',
        b'{"items": ' + b"[" * 40 + b"]" * 40 + b', "total": 1}',
    ],
)
def test_a_list_that_is_not_one_is_an_error_not_an_empty_library(answer: bytes) -> None:
    fake = FakeRomm(LIBRARY)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=answer) if request.url.path == "/api/roms" else fake.answer(request)

    with pytest.raises(UpstreamError):
        list(Romm(BASE, token=TOKEN, client=httpx.Client(transport=httpx.MockTransport(handler))).scan())


def test_a_page_that_never_ends_and_a_huge_answer_are_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRomm(LIBRARY)
    asked: list[int] = []

    def same(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/roms":
            return fake.answer(request)
        asked.append(1)
        return httpx.Response(200, json={"items": fake.games()[:1], "total": 1000})  # the same game, for ever

    with pytest.raises(UpstreamError, match="not whole"):
        list(Romm(BASE, token=TOKEN, client=httpx.Client(transport=httpx.MockTransport(same))).scan())
    assert len(asked) == 2 * romm.ATTEMPTS
    monkeypatch.setattr(romm, "MAX_ANSWER", 100)
    with pytest.raises(UpstreamError, match="larger"):
        list(_romm(fake).scan())


def test_a_list_that_changes_while_it_is_read_is_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(romm, "PAGE", 1)
    fake, late = FakeRomm(LIBRARY), "roms/switch/New [0100ABCD00080000][v0].nsp"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/roms" and request.url.params["offset"] == "1":
            fake.files.setdefault(late, b"new")  # a scan of RomM adds a game between two pages
        return fake.answer(request)

    shop = Romm(BASE, token=TOKEN, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert {e.path for e in shop.scan()} == {*LIBRARY, late}


def test_files_described_badly_are_left_out() -> None:
    fake = FakeRomm(LIBRARY)
    good = fake.games()[0]["files"][0]
    odd = [
        {**good, "id": True},
        {**good, "id": None},
        {**good, "file_size_bytes": -1},
        {**good, "file_size_bytes": "12"},
        {**good, "full_path": "../../etc/x [0100ABCD00010000].nsp"},
        "a file",
        good,
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/roms":
            return httpx.Response(200, json={"items": [{"id": 1, "platform_id": 1, "files": odd}], "total": 1})
        return fake.answer(request)

    shop = Romm(BASE, token=TOKEN, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert [e.path for e in shop.scan()] == [good["full_path"]]


# The relay.


def test_a_file_and_its_ranges_are_relayed_even_right_after_a_start() -> None:
    fake = FakeRomm(LIBRARY)
    shop = _romm(fake)  # the index knows the file from before, this client has read nothing yet
    assert b"".join(shop.stream(MOSS, 5, 10)) == LIBRARY[MOSS][5:15]
    assert b"".join(shop.stream(MOSS)) == LIBRARY[MOSS]
    assert fake.requests[-1].url.raw_path.endswith(b"%20%231%20%26%20100%25%20%5B0100ABCD00020000%5D%5Bv0%5D.xci")


def test_new_numbers_hash_nothing_again_and_never_give_another_file(tmp_path: Path) -> None:
    fake = FakeRomm(LIBRARY)
    runtime = _runtime(tmp_path, fake)
    shop = runtime.shops["romm"]
    assert isinstance(shop, Romm)
    runtime.cycle()
    while runtime.hash_remote("romm"):
        pass
    assert runtime.index.counts() == {"hashed": 4, "pending": 0}

    fake.files = {k: fake.files[k] for k in reversed(fake.files)}  # RomM's database was made again
    assert shop._listed is not None
    shop._listed -= romm.RELIST_EVERY
    assert b"".join(shop.stream(BASE_GAME)) == LIBRARY[BASE_GAME]  # noticed though the size could be the same
    fake.first = 500
    with pytest.raises(UpstreamError, match="no longer lists"):  # the list was read a moment ago: not again yet
        list(shop.stream(BASE_GAME))
    runtime._shop_scanned.clear()
    runtime.cycle()
    assert runtime.index.counts() == {"hashed": 4, "pending": 0}
    assert b"".join(shop.stream(BASE_GAME, 3, 4)) == LIBRARY[BASE_GAME][3:7]


def test_a_file_replaced_by_one_of_the_same_size_is_hashed_again(tmp_path: Path) -> None:
    fake = FakeRomm({BASE_GAME: b"a" * 50})
    runtime = _runtime(tmp_path, fake)
    runtime.cycle()
    assert runtime.hash_remote()
    fake.files[BASE_GAME], fake.dates[BASE_GAME] = b"b" * 50, "2026-12-01T00:00:00+00:00"
    runtime._shop_scanned.clear()
    runtime.cycle()
    assert runtime.index.counts()["pending"] == 1 and runtime.hash_remote()
    assert runtime.index.hashed()[0].sha256 == hashlib.sha256(b"b" * 50).hexdigest()


def test_a_file_that_is_not_the_size_romm_said_is_not_relayed() -> None:
    fake = FakeRomm(LIBRARY)
    shop = _romm(fake)
    list(shop.scan())
    fake.files[BASE_GAME] = b"short"
    for span in ((), (0, 3)):
        with pytest.raises(UpstreamError):
            list(shop.stream(BASE_GAME, *span))


def test_a_download_does_not_wait_for_a_list_being_read() -> None:
    fake = FakeRomm(LIBRARY)
    held, reading = threading.Event(), threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/platforms" and reading.is_set():
            held.wait(5)
        return fake.answer(request)

    shop = Romm(BASE, token=TOKEN, client=httpx.Client(transport=httpx.MockTransport(handler)))
    list(shop.scan())
    reading.set()
    scan = threading.Thread(target=lambda: list(shop.scan()))
    scan.start()
    try:
        assert b"".join(shop.stream(MOSS)) == LIBRARY[MOSS]
        assert scan.is_alive()
    finally:
        held.set()
        scan.join(5)


# Beside the other sources.


def test_a_romm_that_is_off_or_slow_holds_back_no_other_source(tmp_path: Path) -> None:
    fake = FakeRomm({f"roms/switch/G{n:02} [0100ABCD00{n:02}0000][v0].nsp": b"x" for n in range(30)})
    games = tmp_path / "games"
    games.mkdir()
    (games / "Local [0100ABCD00990000][v0].nsp").write_bytes(b"local" * 50)
    runtime = _runtime(tmp_path, fake, FolderSource("games", games), TinfoilSource("shop", "http://shop.test/"))
    name = "Calm Tide [0100CCCC00000000][v0].nsp"
    started, release = threading.Event(), threading.Event()

    def shop(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, json={"files": [{"url": f"games/{name}", "size": 500}]})
        return httpx.Response(200, content=b"y" * 500)

    def slow(request: httpx.Request) -> httpx.Response:
        if "/content/" in request.url.path:
            started.set()
            release.wait(10)
            raise httpx.ConnectError("gone")
        return fake.answer(request)

    runtime.shops["shop"] = Shop("http://shop.test/", client=httpx.Client(transport=httpx.MockTransport(shop)))
    runtime.shops["romm"] = Romm(BASE, token=TOKEN, client=httpx.Client(transport=httpx.MockTransport(slow)))
    runtime.cycle()
    assert {r.source for r in runtime.index.hashed()} == {"games"} and len(runtime.index.pending(100)) == 31
    stuck = threading.Thread(target=runtime.hash_remote, args=("romm",))
    stuck.start()
    try:
        assert started.wait(5)
        assert runtime.hash_remote("shop") is True  # while RomM still holds its own reader
    finally:
        release.set()
        stuck.join(10)
    assert {r.source for r in runtime.index.hashed()} == {"games", "shop"}
    assert runtime._remote_active == 0


def test_an_old_romm_is_refused_and_the_others_go_on(tmp_path: Path) -> None:
    fake = FakeRomm(LIBRARY)
    fake.version = "5.2.0"
    games = tmp_path / "games"
    games.mkdir()
    (games / "Tide [0100ABCD00050000][v0].nsp").write_bytes(b"tide")
    runtime = _runtime(tmp_path, fake, FolderSource("games", games))
    runtime.cycle()
    state = runtime.stats.sources["romm"]
    assert state.reachable is False and state.degraded is False  # at once: no hiccup to wait out
    assert "RomM 5.2.0" in (state.error or "") and "5.3.0 or later" in (state.error or "")
    assert runtime.shops["romm"].outdated is True and [r.source for r in runtime.index.rows()] == ["games"]
    assert {r.url.path for r in fake.requests} == {"/api/heartbeat"}
    assert all("authorization" not in r.headers for r in fake.requests)  # the token is not shown to it
    assert runtime.stats.sources["games"].reachable is True
    fake.version = "5.3.0"  # updated: read again by itself
    runtime.read_now("romm")
    runtime.cycle()
    assert runtime.stats.sources["romm"].error is None and len(runtime.index.rows()) == 5


@pytest.mark.parametrize("version", ["5.3.0", "5.6.0-alpha.1", "dev", "<b>5.5</b>"])
def test_a_recent_romm_or_one_that_gives_no_number_is_read(version: str) -> None:
    fake = FakeRomm(LIBRARY)
    fake.version = version
    shop = _romm(fake)
    assert len(list(shop.scan())) == 4 and shop.outdated is False
    assert shop.version == ("?" if "<" in version else version)


def test_the_pages_say_which_romm_is_needed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROMM_TOKEN", TOKEN)
    fake = FakeRomm(LIBRARY)
    fake.version = "5.2.0"
    with fake.served() as url:
        client, _ = _pages(tmp_path, url)
        client.app.state.runtime.cycle()  # type: ignore[attr-defined]
        page = client.get("/admin/sources").text
        said = "This RomM is version 5.2.0, and the bridge needs 5.3.0 or later"
        assert said in page and "Until then, nothing is read from it." in page
        form = {"csrf": _csrf(page), "kind": "romm", "id": "two", "where": url, "token_env": "ROMM_TOKEN"}
        assert said in client.post("/admin/config/sources/probe", data=form).text


# The settings and the pages.


def test_the_settings_keep_the_name_of_the_variable(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    config = Config(
        uid=new_uid(), sources=[RommSource("romm", "https://romm.test/", token_env="ROMM_TOKEN", pin_spki="ab" * 32)]
    )
    save(path, config)
    assert 'kind = "romm"' in path.read_text() and 'token_env = "ROMM_TOKEN"' in path.read_text()
    assert load(path).sources == config.sources
    assert next(iter(mqtt_sources(tmp_path, config)))["kind"] == "romm"


def mqtt_sources(tmp_path: Path, config: Config) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = mqtt.state(Runtime(config, tmp_path / "state", MemoryLibrary()))["sources"]
    return found


@pytest.mark.parametrize(
    ("lines", "words"),
    [
        ('user = "me"\npassword_env = "PW"', "token_env"),
        ("token_env = 3", "non-empty"),
        ('token_env = ""', "non-empty"),
    ],
)
def test_settings_a_romm_cannot_have_are_refused(tmp_path: Path, lines: str, words: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f'schema = 1\n[[sources]]\nid = "romm"\nkind = "romm"\nurl = "{BASE}"\n{lines}\n')
    with pytest.raises(ConfigError, match=words):
        load(path)


def _pages(tmp_path: Path, url: str) -> tuple[TestClient, Path]:
    path = tmp_path / "config.toml"
    config = Config(uid=new_uid(), name="Test shelf", atlas=False, update_check=False)
    config.sources = [RommSource("romm", url, token_env="ROMM_TOKEN")]
    save(path, config)
    app = make_app(config, tmp_path / "state", run=False, config_path=path)
    return _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False)), path


def test_the_pages_add_try_and_show_a_romm_and_never_its_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("ROMM_TOKEN", TOKEN)
    caplog.set_level(logging.DEBUG)
    fake = FakeRomm({**LIBRARY, "roms/switch/Paper Comet.nsp": b"p"})
    with fake.served() as url:
        client, path = _pages(tmp_path, url)
        client.app.state.runtime.cycle()  # type: ignore[attr-defined]
        pages = [client.get("/admin/sources").text]
        assert "RomM 5.5.2" in pages[0] and "older than" not in pages[0] and "ROMM_TOKEN" in pages[0]
        assert 'Ignored files</dt><dd><a href="/admin/library/ignored">1</a>' in pages[0]
        pages.append(client.get("/admin/library/ignored").text)
        assert "Paper Comet.nsp" in pages[1] and "No title id in the name" in pages[1]
        csrf = _csrf(pages[0])
        form = {"csrf": csrf, "kind": "romm", "id": "two", "where": url, "token_env": "ROMM_TOKEN"}
        pages.append(client.post("/admin/config/sources/probe", data=form).text)
        assert "it lists files. (RomM 5.5.2)" in pages[2]
        bad = client.post("/admin/config/sources/probe", data={**form, "token_env": "rmm_x!"})
        assert bad.status_code == 400
        assert client.post("/admin/config/sources", data=form).status_code == 303
        assert load(path).sources[1] == RommSource("two", url, token_env="ROMM_TOKEN")
        pages.append(client.app.state.admin_pages.report())  # type: ignore[attr-defined]
        pages.append(client.get("/admin/diagnostic").text)
        pages.append(str(client.app.state.admin_pages.diagnostic()))  # type: ignore[attr-defined]
        assert "'token_set': True" in pages[-1]
        pages += [path.read_text(), *(r.getMessage() for r in caplog.records)]
    assert not [p for p in pages if TOKEN in p or TOKEN[4:] in p]
