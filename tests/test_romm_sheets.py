# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The sheets and the images of a RomM: what is taken, what comes first, and what never leaves the bridge."""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.ratings import hidden
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from fake_romm import TOKEN, FakeRomm
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, ConfigError, FolderSource, RommSource, Source, load, save
from lantern_bridge.runtime import Runtime
from lantern_bridge.shop_images import ShopImages
from lantern_bridge.sources.romm import Romm, players, rating, released
from lantern_bridge.sources.sheets import Picture, Sheet
from test_admin import _admin, _csrf

BASE = "http://romm.test/"
FROST = "0100ABCD00010000"
MOSS = "0100ABCD00020000"
FOLDER = "roms/switch/Frost Garden"
FROST_FILE = f"{FOLDER}/Frost Garden [{FROST}][v0].nsp"
MOSS_FILE = f"roms/switch/Moss Walk [{MOSS}][v0].xci"
LIBRARY = {
    FROST_FILE: b"frost" * 40,
    f"{FOLDER}/Frost Garden [0100ABCD00010800][v65536].nsp": b"update" * 30,
    MOSS_FILE: b"moss" * 50,
}
COVER = "assets/romm/resources/roms/1/1/cover/small.png"
SHOT = "assets/romm/resources/roms/1/1/screenshots/0.jpg"
PNG, JPG = b"\x89PNG\r\n\x1a\n" + b"p" * 30, b"\xff\xd8\xff" + b"j" * 30
SAID: dict[str, Any] = {
    "name": "Frost Garden: Winter Edition",
    "is_identified": True,
    "summary": "Tend a glass garden through one long winter.",
    "metadatum": {
        "genres": ["Puzzle", "Simulator", "Gardening"],
        "developers": ["Studio Hoarfrost"],
        "publishers": ["Pale Lantern Games", "Second House"],
        "age_ratings": ["7", "T"],
        "player_count": "1-4",
        "first_release_date": 1700000000000,
    },
    "igdb_metadata": {"age_ratings": [{"rating": "7", "category": "PEGI"}, {"rating": "T", "category": "ESRB"}]},
    "path_cover_small": f"/{COVER}?ts=2026-11-02 10:00:00",
    "path_cover_large": "/assets/romm/resources/roms/1/1/cover/big.png?ts=2026-11-02 10:00:00",
    "url_cover": "https://covers.example.org/x.png",
    "merged_screenshots": [f"/{SHOT}"],
}


def _fake(**said: Any) -> FakeRomm:
    fake = FakeRomm(LIBRARY)
    fake.said[FOLDER] = {**SAID, **said}
    fake.images = {COVER: PNG, SHOT: JPG}
    return fake


def _shop(fake: FakeRomm, *, files: bool = True) -> Romm:
    return Romm(BASE, token=TOKEN, files=files, client=fake.client())


def _runtime(tmp_path: Path, fake: FakeRomm, *more: Source, files: bool = True, first: bool = True) -> Runtime:
    mine: list[Source] = [RommSource("romm", BASE, token_env="ROMM_TOKEN", files=files)]
    config = Config(uid=new_uid(), sources=[*mine, *more] if first else [*more, *mine], atlas=False)
    runtime = Runtime(config, tmp_path / "state", MemoryLibrary())
    runtime.shops["romm"] = _shop(fake, files=files)
    return runtime


def _settle(runtime: Runtime) -> None:
    runtime._shop_scanned.clear()
    runtime.cycle()
    while runtime.hash_remote():
        pass
    runtime.cycle()


# What a sheet is made of.


def test_a_game_becomes_the_sheet_of_the_title_its_files_name() -> None:
    fake = _fake()
    shop = _shop(fake)
    list(shop.scan())
    version = "2026-11-02T10:00:00.250000+00:00"
    assert shop.sheets() == {
        FROST: Sheet(
            FROST,
            name="Frost Garden: Winter Edition",
            summary="Tend a glass garden through one long winter.",
            developer="Studio Hoarfrost",
            publisher="Pale Lantern Games, Second House",
            release="2023-11-14",
            genres=("simulation", "puzzle"),
            tags=("Gardening",),
            players=(1, 4),
            ratings=(("ESRB", "T"), ("PEGI", "7")),
            icon=Picture(BASE + COVER, version=version),
            screenshots=(Picture(BASE + SHOT, version=version),),
        )
    }  # Moss Walk, of which RomM only knows the file, has none


def test_a_name_only_read_from_the_file_is_not_one_unless_someone_changed_it() -> None:
    for name, identified, taken in (
        ("Frost Garden", False, None),
        ("Frost Garden", True, "Frost Garden"),
        ("G", False, "G"),
    ):
        assert _shop(_fake(name=name, is_identified=identified)).sheets()[FROST].name == taken


def test_the_large_cover_is_taken_when_there_is_no_small_one_and_a_long_text_is_a_description() -> None:
    sheet = _shop(_fake(path_cover_small="", summary="a\x00b " * 2000)).sheets()[FROST]
    assert sheet.icon is not None and sheet.icon.address.endswith("/cover/big.png")
    assert sheet.summary is None and sheet.description is not None
    assert len(sheet.description.encode()) <= 4096 and "\x00" not in sheet.description


def test_of_several_games_of_a_title_the_identified_one_is_taken() -> None:
    fake = _fake()
    other = f"roms/switch-2/Frost [{FROST}][v0].nsp"
    fake.files = {other: b"x", **fake.files}
    fake.said[other] = {"summary": "Another one."}
    assert _shop(fake).sheets()[FROST].name == "Frost Garden: Winter Edition"
    fake.missing = {FOLDER}  # gone from RomM's disk: the other one now speaks for the title
    assert _shop(fake).sheets()[FROST].summary == "Another one."
    fake = _fake()
    fake.files[f"{FOLDER}/Moss Walk [{MOSS}][v0].nsp"] = b"y"  # a folder of two games is neither
    assert FROST not in _shop(fake).sheets()


# Ages.


@pytest.mark.parametrize(
    ("board", "value", "found"),
    [
        ("PEGI", "7", ("PEGI", "7")),
        ("PEGI", "PEGI 16", ("PEGI", "16")),
        ("esrb", "E10", ("ESRB", "E10+")),
        ("CLASS_IND", "L", ("CLASSIND", "L")),
        ("ACB", "MA 15+", ("ACB", "MA15+")),
        ("ESRB", "RP", None),
        ("", "12", None),
        ("SS", "12", None),
        ("PEGI", "13", None),
        (None, "12", None),
        ("PEGI", 12, None),
    ],
)
def test_an_age_needs_its_organisation(board: object, value: object, found: tuple[str, str] | None) -> None:
    assert rating(board, value) == found


def test_ages_typed_in_romm_replace_its_providers_and_one_without_organisation_is_dropped() -> None:
    fake = _fake(manual_metadata={"age_ratings": ["PEGI:12", "PEGI:16", "18", "XX:3"]})
    shop = _shop(fake)
    assert shop.sheets()[FROST].ratings == (("PEGI", "16"),)
    assert not [r for r in fake.requests if "rom_ids" in r.url.params]  # nothing more to ask


def test_the_providers_are_asked_once_for_each_change(caplog: pytest.LogCaptureFixture) -> None:
    fake = _fake()
    shop = _shop(fake)

    def asked() -> int:
        return len([r for r in fake.requests if "rom_ids" in r.url.params])

    for _ in range(3):
        list(shop.scan())
        assert shop.sheets()[FROST].ratings
    assert asked() == 1
    fake.said[FOLDER].update(updated_at="2026-12-01T00:00:00+00:00", igdb_metadata={"age_ratings": []})
    list(shop.scan())
    assert shop.sheets()[FROST].ratings == () and asked() == 2

    # a request that fails leaves the sheets, with the ages known before
    fake.said[FOLDER].update(SAID, updated_at="2026-12-01T12:00:00+00:00")
    list(shop.scan())
    assert shop.sheets()[FROST].ratings
    fake.said[FOLDER]["updated_at"] = "2026-12-02T00:00:00+00:00"
    list(shop.scan())
    fake.rights = {"platforms.read"}
    with caplog.at_level(logging.WARNING):
        assert shop.sheets()[FROST].ratings == (("ESRB", "T"), ("PEGI", "7"))
    assert "age ratings cannot be read" in caplog.text and TOKEN not in caplog.text


def test_dates_and_players_are_read_with_care() -> None:
    assert released(1700000000000) == "2023-11-14"
    assert [released(v) for v in (None, 0, -5, True, "1", 10**30)] == [None] * 6
    assert players("1-4") == (1, 4) and players("2") == (1, 2) and players(" 2 - 8 ") == (2, 8)
    assert [players(v) for v in ("1", "4-2", "0-0", "many", None, 4)] == [None] * 6


# A RomM that misbehaves.


@pytest.mark.parametrize(
    "path",
    [
        "https://evil.test/x.png",
        "//evil.test/x.png",
        "/assets/../api/users",
        "/api/users/me",
        "/assets/a\\b.png",
        "",
        None,
        3,
    ],
)
def test_an_image_elsewhere_is_never_followed(path: object) -> None:
    sheet = _shop(_fake(path_cover_small=path, path_cover_large=path, merged_screenshots=[path] * 9)).sheets()[FROST]
    assert sheet.icon is None and sheet.screenshots == ()


def test_sheets_described_badly_say_nothing_and_break_nothing() -> None:
    odd = dict.fromkeys(SAID, 7)
    fake = _fake(
        **{**odd, "metadatum": {"genres": 3, "publishers": [None, 4, {}], "age_ratings": "x"}, "manual_metadata": []}
    )
    shop = _shop(fake)
    assert len(list(shop.scan())) == 3 and FROST not in shop.sheets()


# In the library.


def test_the_sheet_and_the_images_are_served_by_the_bridge(tmp_path: Path) -> None:
    fake = _fake()
    runtime = _runtime(tmp_path, fake)
    _settle(runtime)
    title = runtime.projection.title(FROST)
    assert title is not None and title.icon is not None and title.screenshots is not None
    assert title.icon.url == f"{runtime.projection.library.base}/v1/media/{title.icon.sha256}.png"
    assert title.players is not None and (title.players.min, title.players.max) == (1, 4)
    assert hidden(title.ratings, RatingCap(age=12)) and not hidden(title.ratings, RatingCap(age=13))
    assert "romm.test" not in str(title.to_json()) and TOKEN not in str(title.to_json())
    assert set(runtime.projection.provenance[FROST].values()) == {"source:romm"}
    assert runtime.projection.provenance[MOSS] == {"name": "filename"}
    kept = tmp_path / "state" / "shop-images"
    assert sorted(p.read_bytes() for p in kept.iterdir()) == sorted([PNG, JPG])


def test_a_changed_cover_replaces_the_old_one_which_is_served_until_then(tmp_path: Path) -> None:
    fake = _fake()
    runtime = _runtime(tmp_path, fake)
    _settle(runtime)
    old = runtime.projection.title(FROST)
    assert old is not None and old.icon is not None
    fake.said[FOLDER]["updated_at"] = "2026-12-01T00:00:00+00:00"
    fake.images[COVER] = b"<html>not an image"
    _settle(runtime)
    same = runtime.projection.title(FROST)
    assert same is not None and same.icon == old.icon  # the new one cannot be read: the old one stays
    fake.images[COVER] = PNG + b"new"
    runtime.projection._picture_retry.clear()
    _settle(runtime)
    new = runtime.projection.title(FROST)
    assert new is not None and new.icon is not None and new.icon.sha256 != old.icon.sha256
    assert not (tmp_path / "state" / "shop-images" / f"{old.icon.sha256}.png").exists()
    fake.said[FOLDER].update(path_cover_small="", path_cover_large="")
    _settle(runtime)
    _settle(runtime)
    bare = runtime.projection.title(FROST)
    assert bare is not None and bare.icon is None
    assert len(list((tmp_path / "state" / "shop-images").iterdir())) == 1  # the screenshot


def test_each_field_comes_from_the_first_source_that_has_it(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _fake(summary=None))
    _settle(runtime)
    projection = runtime.projection
    projection.sheets["other"] = {
        FROST: Sheet(FROST, name="Theirs", summary="Theirs too."),
        MOSS: Sheet(MOSS, name="Moss Walk Deluxe"),
    }
    projection._refresh_titles()
    where = projection.provenance[FROST]
    assert where["name"] == "source:romm" and where["summary"] == "source:other"
    assert projection.provenance[MOSS]["name"] == "source:other"
    projection.order = {"other": 0, "romm": 1}
    projection._refresh_titles()
    title = projection.title(FROST)
    assert title is not None and title.name == "Theirs" and title.icon is not None  # the cover is still RomM's
    assert projection.provenance[FROST]["icon"] == "source:romm"


def test_only_the_sheets_when_the_files_are_read_on_the_disk(tmp_path: Path) -> None:
    games = tmp_path / "games"
    games.mkdir()
    (games / f"Frost Garden [{FROST}][v0].nsp").write_bytes(b"frost" * 40)
    fake = _fake()
    runtime = _runtime(tmp_path, fake, FolderSource("games", games), files=False, first=False)
    _settle(runtime)
    assert {r.source for r in runtime.index.rows()} == {"games"}
    title = runtime.projection.title(FROST)
    assert title is not None and title.name == "Frost Garden: Winter Edition" and title.icon is not None
    assert not [r for r in fake.requests if "/content/" in r.url.path]


def test_images_of_titles_the_bridge_does_not_have_are_not_read(tmp_path: Path) -> None:
    fake = _fake()
    runtime = _runtime(tmp_path, fake, files=False)
    _settle(runtime)
    assert runtime.projection.sheets["romm"] and not [r for r in fake.requests if "/assets/" in r.url.path]


def test_a_romm_that_stops_answering_does_not_hold_the_pass_back(tmp_path: Path) -> None:
    fake = FakeRomm({f"roms/switch/G{n} [0100ABCD000{n}0000][v0].nsp": b"x" * n for n in range(1, 10)})
    for path in fake.files:
        fake.said[path] = {"path_cover_small": f"/assets/{path[12:14]}.png"}
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/assets/"):
            asked.append(request.url.path)
            raise httpx.ConnectTimeout("slow")
        return fake.answer(request)

    runtime = _runtime(tmp_path, fake)
    runtime.shops["romm"] = Romm(BASE, token=TOKEN, client=httpx.Client(transport=httpx.MockTransport(handler)))
    runtime.cycle()
    while runtime.hash_remote():
        pass
    runtime.cycle()
    assert len(asked) == 3 and runtime.projection.served()[1] == 9


def test_the_folder_of_images_has_a_limit_and_forgets_an_earlier_run(tmp_path: Path) -> None:
    folder = tmp_path / "shop-images"
    folder.mkdir()
    (folder / ("ab" * 32 + ".png")).write_bytes(PNG)
    (folder / "notes.txt").write_text("mine")
    images = ShopImages(folder, cap=60)
    ref = images.keep(PNG, "png")
    assert Path(ref.path).read_bytes() == PNG and images.keep(PNG, "png") == ref and images.total == len(PNG)
    with pytest.raises(ValueError, match="already take"):
        images.keep(JPG, "jpg")
    assert images.sweep(()) == 1
    assert {p.name for p in folder.iterdir()} == {f"{ref.sha256}.png", "notes.txt"}
    images.drop(f"{ref.sha256}.png")
    assert images.total == 0 and {p.name for p in folder.iterdir()} == {"notes.txt"}


# The settings and the pages.


def test_the_setting_is_kept_and_checked(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    source = RommSource("romm", BASE, token_env="ROMM_TOKEN", files=False)
    save(path, Config(uid=new_uid(), sources=[source]))
    assert "files = false" in path.read_text() and load(path).sources == [source]
    save(path, Config(uid=new_uid(), sources=[replace(source, files=True)]))
    assert "files" not in path.read_text()
    path.write_text(f'schema = 1\n[[sources]]\nid = "romm"\nkind = "romm"\nurl = "{BASE}"\nfiles = "no"\n')
    with pytest.raises(ConfigError, match="files"):
        load(path)


def test_the_pages_offer_the_sheets_alone_and_show_what_was_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("ROMM_TOKEN", TOKEN)
    caplog.set_level(logging.DEBUG)
    with _fake().served() as url:
        path = tmp_path / "config.toml"
        config = Config(uid=new_uid(), name="Test shelf", atlas=False, update_check=False)
        config.sources = [RommSource("romm", url, token_env="ROMM_TOKEN")]
        save(path, config)
        app = make_app(config, tmp_path / "state", run=False, config_path=path)
        client = _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False))
        _settle(app.state.runtime)
        page = client.get(f"/admin/library/{FROST}").text
        assert "Frost Garden: Winter Edition" in page and "PEGI 7" in page and "Age ratings" in page
        assert client.get(f"/admin/library/{FROST}/image/icon").content == PNG
        form = {
            "csrf": _csrf(client.get("/admin/sources").text),
            "kind": "romm",
            "id": "two",
            "where": url,
            "token_env": "ROMM_TOKEN",
            "sheets_only": "on",
        }
        tried = client.post("/admin/config/sources/probe", data=form).text
        assert "only its sheets and covers are taken" in tried and 'name="sheets_only" checked' in tried
        assert client.post("/admin/config/sources", data=form).status_code == 303
        assert load(path).sources[1] == RommSource("two", url, token_env="ROMM_TOKEN", files=False)
        assert "sheets only" in client.get("/admin/sources").text
        assert TOKEN not in page + tried + caplog.text
