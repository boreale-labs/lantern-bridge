# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The images an administrator puts in place of those of the sources: judged by their bytes, cleared of what they say
of the place and the person, served before every source, kept in the backups, and gone with one gesture. The images and
the games are made up."""

from __future__ import annotations

import json
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge import backup, complete, sheet_edits, sheet_images
from lantern_bridge.config import save
from lantern_bridge.sheet_images import ImageProblem, clean
from test_admin import _csrf
from test_age import KEY
from test_complete import PUBLIC
from test_sheet_edits import GAME, PAGE, _served


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(width: int = 4, height: int = 2, *extra: bytes) -> bytes:
    pixels = zlib.compress(b"".join(b"\0" + b"\x20\x40\x60" * width for _ in range(height)))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + b"".join(extra)
        + _chunk(b"IDAT", pixels)
        + _chunk(b"IEND", b"")
    )


def _segment(marker: int, data: bytes) -> bytes:
    return bytes((0xFF, marker)) + struct.pack(">H", len(data) + 2) + data


def _exif(orientation: int) -> bytes:
    tiff = b"MM\0*" + struct.pack(">IH", 8, 2)
    tiff += struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0)
    tiff += struct.pack(">HHII", 0x8825, 4, 1, 999) + b"\0\0\0\0" + b"GPS-made-up"
    return _segment(0xE1, b"Exif\0\0" + tiff)


def jpeg(width: int = 6, height: int = 3, *extra: bytes) -> bytes:
    frame = _segment(0xC0, b"\x08" + struct.pack(">HH", height, width) + b"\x01\x01\x11\x00")
    scan = _segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x12\xff\x00\x34\xff\xd0\x56"
    return b"\xff\xd8" + b"".join(extra) + frame + scan + b"\xff\xd9"


def gif(width: int = 5, height: int = 4, *extra: bytes) -> bytes:
    screen = b"GIF89a" + struct.pack("<HH", width, height) + b"\x80\0\0" + b"\0\0\0\xff\xff\xff"
    frame = b"\x2c" + struct.pack("<HHHH", 0, 0, width, height) + b"\0\x02\x02\x4c\x01\0"
    return screen + b"".join(extra) + frame + b"\x3b"


def test_each_kind_is_known_by_its_bytes_and_measured() -> None:
    for data, extension, size in ((png(), "png", (4, 2)), (jpeg(), "jpg", (6, 3)), (gif(), "gif", (5, 4))):
        found = clean(data)
        assert (found.data, found.extension, (found.width, found.height)) == (data, extension, size)


def test_what_a_file_says_of_its_place_and_its_person_is_removed() -> None:
    said = _chunk(b"tEXt", b"Author\0made up") + _chunk(b"eXIf", b"made up") + _chunk(b"tIME", b"\0" * 7)
    assert clean(png(4, 2, said) + b"trailing secret").data == png()
    comment = _segment(0xFE, b"made up")
    xmp = _segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0made up")
    assert clean(jpeg(6, 3, comment, xmp) + b"trailing secret").data == jpeg()
    note = b"\x21\xfe\x07made up\0"
    app = b"\x21\xff\x0bXMP DataXMP\x07made up\0"
    loop = b"\x21\xff\x0bNETSCAPE2.0\x03\x01\0\0\0"
    assert clean(gif(5, 4, note, loop, app) + b"trailing").data == gif(5, 4, loop)


def test_a_turned_photograph_keeps_only_its_turn() -> None:
    found = clean(jpeg(6, 3, _exif(6)))
    assert b"GPS-made-up" not in found.data and b"Exif" in found.data
    assert (found.width, found.height) == (3, 6)
    assert clean(found.data).data == found.data
    assert b"Exif" not in clean(jpeg(6, 3, _exif(1))).data


def test_the_colours_of_a_jpeg_stay() -> None:
    keep = (
        _segment(0xE0, b"JFIF\0\x01\x02\0\0\x01\0\x01\0\0"),
        _segment(0xE2, b"ICC_PROFILE\0\x01\x01made up"),
        _segment(0xEE, b"Adobe\0\x64\0\0\0\0\x01"),
    )
    assert clean(jpeg(6, 3, *keep)).data == jpeg(6, 3, *keep)


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>", "type"),
        (b"RIFF\0\0\0\0WEBPVP8 ", "type"),
        (b"", "type"),
        (png()[:40], "broken"),
        (jpeg()[:-2], "broken"),
        (gif()[:-1], "broken"),
        (png(4097, 1), "dimensions"),
        (png(0, 2), "dimensions"),
        (png() + b"\0" * (8 << 20), "size"),
    ],
)
def test_what_is_not_a_still_picture_of_reasonable_size_is_refused(data: bytes, why: str) -> None:
    with pytest.raises(ImageProblem) as refused:
        clean(data)
    assert refused.value.why == why


def test_the_folder_has_a_cap_and_names_files_by_content(tmp_path: Path) -> None:
    first, second = clean(png(4, 2)), clean(png(8, 2))
    folder = sheet_images.Folder(tmp_path / "sheet-images", cap=len(first.data) + 1)
    name = folder.keep(first)
    assert folder.keep(first) == name and (tmp_path / "sheet-images" / name).read_bytes() == first.data
    with pytest.raises(ImageProblem) as full:
        folder.keep(second)
    assert full.value.why == "full"
    folder.drop(name)
    assert not (tmp_path / "sheet-images" / name).exists() and folder.ref(name) is None


def _send(client: Any, token: str, files: list[tuple[str, tuple[str, bytes]]], **fields: str) -> Any:
    return client.post(PAGE, data={"csrf": token, **fields}, files=files)


def test_the_images_sent_are_served_first_and_leave_with_one_gesture(tmp_path: Path) -> None:
    app, client = _served(tmp_path)
    runtime = app.state.runtime
    page = client.get(PAGE).text
    assert 'enctype="multipart/form-data"' in page and 'type="file"' in page
    token = _csrf(page)

    edition = runtime.projection.edition
    saved = _send(
        client,
        token,
        [
            ("icon", ("cover.png", png(4, 4))),
            ("banner", ("wide.jpg", jpeg())),
            ("screenshots", ("a.gif", gif())),
            ("screenshots", ("b.png", png(8, 2))),
        ],
        name="Moss Garden",
    )
    assert saved.status_code == 303 and saved.headers["location"] == f"/admin/library/{GAME}?m=sheet_saved"
    sheet = runtime.projection.title(GAME)
    assert sheet.name == "Moss Garden" and (sheet.icon.width, sheet.icon.height) == (4, 4)
    assert (sheet.banner.width, sheet.banner.height) == (6, 3) and len(sheet.screenshots) == 2
    assert runtime.projection.provenance[GAME]["icon"] == "upload"
    assert runtime.projection.edition > edition
    media = runtime.projection.library.media(sheet.icon.url.rsplit("/", 1)[-1])
    assert Path(media.path).read_bytes() == png(4, 4) and sheet.icon.sha256 == media.sha256
    assert client.get(f"/admin/library/{GAME}/image/icon").content == png(4, 4)
    assert client.get(f"/admin/library/{GAME}/image/shot-1").content == png(8, 2)

    runtime.cycle()  # the sources are read again: nothing put here is lost
    assert runtime.projection.title(GAME).icon.sha256 == sheet.icon.sha256

    # one screenshot taken off, another added: the rest stays
    first = runtime.sheet_edits.images(GAME)["screenshots"][0].file
    assert f'name="drop_{first}"' in client.get(PAGE).text
    _send(client, token, [("screenshots", ("c.png", png(2, 2)))], name="Moss Garden", **{f"drop_{first}": "on"})
    kept = runtime.sheet_edits.images(GAME)["screenshots"]
    assert [(k.width, k.height) for k in kept] == [(8, 2), (2, 2)]
    assert not (tmp_path / "state" / "sheet-images" / first).exists()

    gone = runtime.sheet_edits.images(GAME)["icon"][0].file
    client.post(PAGE, data={"csrf": token, "name": "Moss Garden", "revert": "icon"})
    assert runtime.projection.title(GAME).icon is None
    assert runtime.projection.library.media(gone) is None
    assert not (tmp_path / "state" / "sheet-images" / gone).exists()

    client.post(PAGE, data={"csrf": token, "revert": "*"})
    sheet = runtime.projection.title(GAME)
    assert (sheet.banner, sheet.screenshots) == (None, None)
    assert runtime.sheet_edits.images(GAME) == {} and list((tmp_path / "state" / "sheet-images").iterdir()) == []


@pytest.mark.parametrize(
    "files",
    [
        [("icon", ("x.svg", b"<svg/>"))],
        [("banner", ("x.png", png(5000, 1)))],
        [("screenshots", (f"{n}.png", png(n, 1))) for n in range(1, 10)],
    ],
)
def test_one_image_refused_saves_nothing(tmp_path: Path, files: list[tuple[str, tuple[str, bytes]]]) -> None:
    app, client = _served(tmp_path)
    token = _csrf(client.get(PAGE).text)
    refused = _send(client, token, [("icon", ("ok.png", png())), *files], name="Moss Garden")
    assert refused.status_code == 400 and "Not saved" in refused.text and "Moss Garden" in refused.text
    assert app.state.runtime.sheet_edits.get(GAME) == {} and app.state.runtime.sheet_edits.images(GAME) == {}
    assert not list((tmp_path / "state").glob("sheet-images/*"))


def test_a_form_too_large_is_said_so_and_a_form_without_token_is_refused(tmp_path: Path) -> None:
    app, client = _served(tmp_path)
    token = _csrf(client.get(PAGE).text)
    big = png() + b"\0" * (7 << 20)
    refused = _send(client, token, [("screenshots", (f"{n}.png", big)) for n in range(6)])
    assert refused.status_code == 400 and "together" in refused.text
    assert client.post(PAGE, files=[("icon", ("a.png", png()))]).status_code == 403
    assert app.state.runtime.sheet_edits.images(GAME) == {}


def test_the_images_are_in_the_backup_and_come_back(tmp_path: Path) -> None:
    app, client = _served(tmp_path)
    token = _csrf(client.get(PAGE).text)
    _send(client, token, [("icon", ("cover.png", png(4, 4)))])
    name = app.state.runtime.sheet_edits.images(GAME)["icon"][0].file
    state = tmp_path / "state"
    config = state / "config.toml"
    save(config, app.state.runtime.config)
    out = tmp_path / "backup.zip"
    assert f"sheet-images/{name}" in backup.make(state, config, out)
    assert f"sheet-images/{name}" in backup.verify(out)
    blank = tmp_path / "blank"
    backup.restore(out, blank, blank / "config.toml")
    assert (blank / "sheet-images" / name).read_bytes() == png(4, 4)
    with zipfile.ZipFile(out, "a") as archive:
        archive.writestr("sheet-images/../escape", b"no")
    with pytest.raises(backup.BackupError):
        backup.verify(out)


def test_the_images_are_in_the_complete_copy_and_come_back(tmp_path: Path) -> None:
    app, client = _served(tmp_path)
    token = _csrf(client.get(PAGE).text)
    _send(client, token, [("banner", ("wide.png", png(8, 2)))])
    name = app.state.runtime.sheet_edits.images(GAME)["banner"][0].file
    state = tmp_path / "state"
    save(state / "config.toml", app.state.runtime.config)
    out = tmp_path / "copy.age"
    complete.make(state, state / "config.toml", out, PUBLIC)
    blank = tmp_path / "blank"
    complete.restore(out, blank, blank / "config.toml", KEY)
    assert (blank / "sheet-images" / name).read_bytes() == png(8, 2)


def test_an_image_left_alone_keeps_what_this_version_does_not_know(tmp_path: Path) -> None:
    path = tmp_path / sheet_edits.FILE
    icon = {"file": "a" * 64 + ".png", "width": 4, "height": 4, "alt": "made up"}
    path.write_text(json.dumps({"schema": 1, "titles": {GAME: {"icon": icon}}}))
    store = sheet_edits.Store(path)
    assert store.put(GAME, {"name": "Moss Garden"}, store.images(GAME)) == ["name"]
    assert json.loads(path.read_text())["titles"][GAME] == {"icon": icon, "name": "Moss Garden"}
