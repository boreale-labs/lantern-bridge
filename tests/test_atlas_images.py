# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The covers and artworks of Atlas, taken once and served by the bridge. No test touches the network."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from lantern_bridge.atlas import _entry
from lantern_bridge.atlas_images import HOST, AtlasImages, jpeg_size
from lantern_bridge.config import Config, ConfigError, load, save
from test_atlas import QUEST, _shelf


def jpeg(width: int, height: int, filler: int = 0) -> bytes:
    """The smallest thing that reads as a JPEG: a start, a frame header with the size, filler, an end."""
    frame = (
        b"\xff\xc0\x00\x11\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    )
    return b"\xff\xd8\xff\xe0\x00\x04\x00\x00" + frame + bytes([filler % 256]) * 40 + b"\xff\xd9"


def _images(
    tmp_path: Path,
    seen: list[httpx.Request] | None = None,
    *,
    cap_mib: int = 512,
    status: int = 200,
    body: bytes | None = None,
) -> AtlasImages:
    def answer(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        name = request.url.path.rsplit("/", 1)[-1]
        data = body if body is not None else jpeg(264, 374, sum(name.encode()))
        return httpx.Response(status, content=data if status == 200 else b"", headers={"content-type": "image/jpeg"})

    return AtlasImages(
        tmp_path / "atlas-images", cap_mib=cap_mib, client=httpx.Client(transport=httpx.MockTransport(answer)), pause=0
    )


def test_a_jpegs_size_is_read_from_its_frame_header() -> None:
    assert jpeg_size(jpeg(264, 374)) == (264, 374)
    assert jpeg_size(b"\xff\xd8") is None and jpeg_size(b"nope") is None


def test_the_ids_of_images_are_letters_and_digits_only() -> None:
    entry = _entry({"name": "x", "igdb_cover": "co1mxf", "igdb_art": "../etc/passwd"})
    assert entry is not None and entry.cover == "co1mxf" and entry.art is None
    assert _entry({"name": "x", "igdb_cover": 5}).cover is None  # type: ignore[union-attr]


def test_an_image_is_taken_once_from_igdbs_host_and_kept_by_content(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    images = _images(tmp_path, seen)
    stored = images.fetch("cover", "co1mxf")
    assert stored is not None and (stored.width, stored.height) == (264, 374)
    assert str(seen[0].url) == f"{HOST}/t_cover_big_2x/co1mxf.jpg" and len(seen) == 1
    assert stored.path.name == f"{stored.sha256}.jpg" and stored.path.read_bytes().startswith(b"\xff\xd8")
    assert images.get("cover", "co1mxf") == stored and len(seen) == 1  # asked again: from the folder
    images.save()
    again = AtlasImages(tmp_path / "atlas-images")  # a restart keeps them
    assert again.get("cover", "co1mxf") is not None and not again.due("cover", "co1mxf")


def test_a_reply_that_is_not_an_image_or_too_big_or_a_redirect_is_not_kept(tmp_path: Path) -> None:
    assert _images(tmp_path, body=b"<html>no</html>").fetch("cover", "co1mxf") is None
    assert _images(tmp_path, body=jpeg(1, 1) + b"x" * (2 << 20)).fetch("cover", "co1mxf") is None
    redirected = _images(tmp_path, status=302)
    assert redirected.fetch("cover", "co1mxf") is None and not redirected.due("cover", "co1mxf")
    assert not list((tmp_path / "atlas-images").glob("*.jpg"))


def test_an_image_igdb_does_not_have_waits_a_week_and_a_failure_a_day(tmp_path: Path) -> None:
    missing = _images(tmp_path, status=404)
    assert missing.fetch("art", "ar58gd") is None
    assert 6 * 86400 < missing._later["art/ar58gd"] - time.time() <= 7 * 86400
    broken = _images(tmp_path, status=500)
    assert broken.fetch("art", "ar58gd") is None
    assert 0 < broken._later["art/ar58gd"] - time.time() <= 86400


def test_a_kind_or_an_id_that_is_not_known_is_never_requested(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    images = _images(tmp_path, seen)
    assert images.fetch("cover", "../x") is None and images.fetch("video", "co1mxf") is None
    assert images.fetch("cover", "CO1MXF") is None and seen == []


def test_over_its_limit_the_folder_drops_the_images_used_longest_ago(tmp_path: Path) -> None:
    images = _images(tmp_path)
    images.cap = 3 * len(jpeg(264, 374)) + 10
    for n in range(3):
        assert images.fetch("cover", f"co{n}aaa") is not None
    images.get("cover", "co0aaa")  # used again: it stays
    time.sleep(0.01)
    assert images.fetch("cover", "co9zzz") is not None
    assert images.get("cover", "co1aaa") is None and images.get("cover", "co0aaa") is not None
    assert len(images.evicted()) == 1 and images.evicted() == []
    assert images.total <= images.cap


def test_a_folder_of_a_newer_schema_is_read_as_absent_and_not_written_over(tmp_path: Path) -> None:
    folder = tmp_path / "atlas-images"
    folder.mkdir()
    (folder / "index.json").write_text(json.dumps({"schema": 9, "images": {}, "future": True}))
    images = _images(tmp_path)
    assert images.fetch("cover", "co1mxf") is None
    images.save()
    assert json.loads((folder / "index.json").read_text())["schema"] == 9


def test_the_settings_are_on_by_default_kept_in_the_file_and_checked(tmp_path: Path) -> None:
    config = Config(uid="0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a")
    assert config.atlas_images is True and config.atlas_images_mib == 512
    path = tmp_path / "config.toml"
    save(path, Config(uid=config.uid, atlas_images=False, atlas_images_mib=64))
    loaded = load(path)
    assert loaded.atlas_images is False and loaded.atlas_images_mib == 64
    for bad in ("atlas_images = 3", "atlas_images_mib = 4", "atlas_images_mib = 99999", 'atlas_images_mib = "x"'):
        path.write_text(f'schema = 1\nuid = "{config.uid}"\n{bad}\n')
        with pytest.raises(ConfigError):
            load(path)


def _with_images(tmp_path: Path, seen: list[httpx.Request]) -> TestClient:
    client = _shelf(tmp_path)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.atlas_images = runtime.projection.atlas_images = _images(tmp_path, seen)
    return client


def test_the_cover_of_atlas_becomes_the_icon_served_from_the_bridge_and_says_so(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    client = _with_images(tmp_path, seen)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    assert runtime.projection.title(QUEST).icon is None  # not yet: the first pass takes it
    runtime.cycle(batch=5)
    sheet = runtime.projection.title(QUEST)
    assert sheet is not None and sheet.icon is not None and sheet.banner is None  # DOC names a cover, no artwork
    assert sheet.icon.url.startswith(runtime.projection.library.base + "/v1/media/") and not sheet.icon.url.startswith(
        "https://images.igdb"
    )
    assert (sheet.icon.width, sheet.icon.height) == (264, 374) and sheet.icon.sha256
    assert runtime.projection.provenance[QUEST]["icon"] == "atlas"
    assert [str(r.url) for r in seen] == [f"{HOST}/t_cover_big_2x/co1mxf.jpg"]
    runtime.cycle(batch=5)  # nothing more to take
    assert len(seen) == 1
    image = client.get(f"/admin/library/{QUEST}/image/icon")
    assert image.status_code == 200 and image.content.startswith(b"\xff\xd8")
    assert "Atlas" in client.get(f"/admin/library/{QUEST}").text


def test_an_image_a_source_gives_wins_over_atlas_and_nothing_is_taken(tmp_path: Path) -> None:
    from lantern._generated.models import Image
    from lantern.server.files import FileRef

    from lantern_bridge.sources.sheets import Picture, Sheet

    seen: list[httpx.Request] = []
    client = _with_images(tmp_path, seen)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    projection = runtime.projection
    picture = Picture("https://shop.example.org/icon.png", 8, 8)
    projection.sheets = {"games": {QUEST: Sheet(QUEST, icon=picture)}}
    ref = FileRef.of_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 8, "image/png")
    name = projection.library.add_media(ref, "png")
    projection._pictures[("games", picture.address)] = Image(
        url=f"{projection.library.base}/v1/media/{name}", width=8, height=8, sha256=ref.sha256
    )
    runtime.cycle(batch=5)
    assert seen == [] and projection.provenance[QUEST]["icon"] == "source:games"


def test_with_the_setting_off_igdb_is_never_called(tmp_path: Path) -> None:
    client = _shelf(tmp_path)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.projection.atlas_images = None
    assert runtime.projection.fetch_atlas_images() == 0
    assert runtime.projection.title(QUEST).icon is None


def test_images_taken_again_stay_until_the_new_copy_is_here(tmp_path: Path) -> None:
    client = _with_images(tmp_path, [])
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.cycle(batch=5)
    first = runtime.projection.title(QUEST).icon
    images = runtime.atlas_images
    images._client = _images(tmp_path, status=500)._client  # IGDB is out of reach
    images.renew()
    assert images.stale == 1
    runtime.cycle(batch=5)
    assert runtime.projection.title(QUEST).icon == first and images.stale == 1
    assert images.get("cover", "co1mxf") is not None
    images._client = _images(tmp_path, body=jpeg(264, 374, 7))._client  # and back, with another picture
    images.renew()
    old = images.get("cover", "co1mxf")
    runtime.cycle(batch=5)
    sheet = runtime.projection.title(QUEST)
    assert images.stale == 0 and sheet.icon != first and not old.path.exists()
    served = client.get(f"/admin/library/{QUEST}/image/icon")
    assert served.status_code == 200 and hashlib.sha256(served.content).hexdigest() == sheet.icon.sha256


def test_an_image_held_in_a_smaller_size_is_served_until_the_larger_one_takes_its_place(tmp_path: Path) -> None:
    images = _images(tmp_path, body=jpeg(264, 374))
    old = images.obtain("cover", "co1mxf")
    assert old is not None
    images.save()
    index = tmp_path / "atlas-images" / "index.json"
    held = json.loads(index.read_text())
    del held["sizes"]  # as a version that only took cover_big left it
    index.write_text(json.dumps(held))
    seen: list[httpx.Request] = []
    images = _images(tmp_path, seen, body=jpeg(528, 748))
    assert images.get("cover", "co1mxf") is not None and images.due("cover", "co1mxf")
    fresh = images.fetch("cover", "co1mxf")
    assert fresh is not None and (fresh.width, fresh.height) == (528, 748) and not old.path.exists()
    images.save()
    assert not _images(tmp_path).due("cover", "co1mxf")
    assert [str(r.url) for r in seen] == [f"{HOST}/t_cover_big_2x/co1mxf.jpg"]


def test_a_wide_cover_of_an_edition_gives_way_to_the_cover_of_its_game(tmp_path: Path) -> None:
    client = _shelf(tmp_path)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    atlas = runtime.atlas
    other = "0100ABCD00020000"
    games = dict(atlas._state[0])
    games[other] = {"name": "The game", "igdb_cover": "cogame"}
    games[QUEST] = {**games[QUEST], "igdb_cover": "cowide"}
    atlas._state = (games, {})
    atlas.sides["editions"].data[QUEST] = other

    def answer(request: httpx.Request) -> httpx.Response:
        wide = "cowide" in request.url.path
        return httpx.Response(200, content=jpeg(528, 415, 1) if wide else jpeg(528, 704, 2))

    runtime.atlas_images = runtime.projection.atlas_images = AtlasImages(
        tmp_path / "atlas-images", client=httpx.Client(transport=httpx.MockTransport(answer)), pause=0
    )
    runtime.cycle(batch=5)
    sheet = runtime.projection.title(QUEST)
    assert sheet is not None and sheet.icon is not None and (sheet.icon.width, sheet.icon.height) == (528, 704)
