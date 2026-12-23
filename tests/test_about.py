# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the server says of itself: the `[about]` table, the logo and its checks, the form, the backup."""

from __future__ import annotations

import base64
import json
import os
import re
import struct
import zlib
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from lantern.icon import ICON_LIMIT, icon_problem
from lantern.models import ServerIcon
from lantern.uid import new_uid

from lantern_bridge import about, backup
from lantern_bridge.config import About, Config, ConfigError, load, parse_text, save
from test_admin import _admin, _client

VECTORS = Path(__file__).parent.parent / "sdk/spec/vectors/server-icon.json"


def _png(shade: int) -> bytes:
    """A square of 64 pixels a side, of one grey."""
    chunks = (
        (b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 0, 0, 0, 0)),
        (b"IDAT", zlib.compress((b"\0" + bytes([shade]) * 64) * 64)),
        (b"IEND", b""),
    )
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data)) for kind, data in chunks
    )


PNG, OTHER = _png(40), _png(200)
HANDSHAKE = "/.well-known/lantern"


def _post(client: TestClient, **fields: str) -> Any:
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/admin/config/about").text)
    assert csrf
    return client.post("/admin/config/about", data={"csrf": csrf.group(1), **fields})


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _kept(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in tmp_path.rglob("server-icon/*"))


def test_nothing_is_said_until_the_operator_writes_it(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    assert "about" not in client.get(HANDSHAKE).json()
    assert parse_text("schema = 1\n[about]\nprovider = '  '\n").about == About()


def test_the_form_comes_filled_in_and_nothing_is_published_before_it_is_saved(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    page = client.get("/admin/config/about").text
    assert 'name="provider" value="Test shelf"' in page and about.WELCOME in page
    assert re.search(r'value="lantern" aria-label="Lantern" checked', page)
    assert "Publish this presentation" in page and "about" not in client.get(HANDSHAKE).json()
    _post(client, icon="lantern", provider="Test shelf")
    page = client.get("/admin/config/about").text
    assert "Publish this presentation" not in page and about.WELCOME not in page  # what was left empty stays so
    assert client.get(HANDSHAKE).json()["about"]["provider"] == "Test shelf"


def test_what_is_suggested_is_what_the_handshake_may_say() -> None:
    page = "https://shelf.example.org/account"
    assert about.suggested("Shelf", page, str) == About("Shelf", about.WELCOME, None, page)
    assert about.suggested("two\nlines", "https://user@shelf.example.org/account", str) == About(text=about.WELCOME)
    assert about.suggested("", "", str) == About(text=about.WELCOME)


@pytest.mark.parametrize("name", about.LOGOS)
def test_each_logo_the_bridge_comes_with_is_one_a_client_accepts(name: str) -> None:
    assert about.check_icon(about.logo(name)) == "image/png"
    assert ElementTree.fromstring(about.logo(name, "svg")).tag.endswith("}svg")


def test_a_logo_of_the_bridge_is_picked_shown_as_chosen_and_kept(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    assert _post(client, icon="cat").status_code == 303
    said = client.get(HANDSHAKE).json()["about"]
    assert client.get(said["icon"]["url"]).content == about.logo("cat")
    page = client.get("/admin/config/about").text
    assert re.search(r'value="cat" aria-label="Cat" checked', page) and 'value="keep"' not in page
    _post(client, icon="cat", provider="Camille")
    assert len(_kept(tmp_path)) == 1
    refused = _post(client, icon="../bridge", provider="Camille")
    assert refused.status_code == 400 and about.NOT_LISTED in refused.text
    assert client.get("/admin/static/logos/cat.svg").headers["content-type"] == "image/svg+xml"
    assert client.get("/admin/static/logos/dog.svg").status_code == 404


def test_the_table_is_checked_kept_and_written_back(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    said = About("Camille", "The shelf.\nWelcome.", "https://shelf.example.org", None, "logo.png", {"later": 1})
    save(path, Config(uid=new_uid(), about=said))
    assert load(path).about == said
    for bad in (
        "about = 3",
        "[about]\nprovider = 3",
        '[about]\nprovider = "two\\nlines"',
        f'[about]\nprovider = "{"x" * 513}"',
        f'[about]\ntext = "{"x" * 4097}"',
        '[about]\nwebsite = "http://shelf.example.org"',
        '[about]\naccount_url = "https://user@shelf.example.org/"',
        '[about]\nicon = "a\\u0000b"',
    ):
        with pytest.raises(ConfigError):
            parse_text(f"schema = 1\n{bad}\n")


@pytest.mark.conformance
def test_a_logo_a_client_would_show_is_taken_and_an_animated_one_is_not() -> None:
    """The specification's vectors, which only the conformance job has (the SDK's own submodules)."""
    cases = [c for c in json.loads(VECTORS.read_text("utf-8"))["cases"] if c["problem"] in (None, "animated")]
    assert {c["problem"] for c in cases} == {None, "animated"}
    for case in cases:
        data = base64.b64decode(case["data"])
        if case["problem"]:
            with pytest.raises(ConfigError, match=re.escape(about.ANIMATED)):
                about.check_icon(data)
        else:
            assert about.check_icon(data) == case["icon"]["type"], case["name"]


def test_what_is_wrong_with_a_logo_is_said(tmp_path: Path) -> None:
    wide = PNG[:16] + (128).to_bytes(4, "big") + PNG[20:]
    small = PNG[:16] + (32).to_bytes(4, "big") * 2 + PNG[24:]
    for data, said in (
        (b"GIF89a" + bytes(40), about.NOT_AN_IMAGE),
        (b"", about.NOT_AN_IMAGE),
        (PNG + bytes(ICON_LIMIT), about.TOO_BIG),
        (wide, about.NOT_SQUARE),
        (small, about.NOT_SQUARE),
        (PNG[:33] + b"\0\0\0\x08acTL" + bytes(12) + PNG[33:], about.ANIMATED),
    ):
        with pytest.raises(ConfigError, match=re.escape(said)):
            about.keep_icon(tmp_path / "config.toml", data)
    assert _kept(tmp_path) == []


def test_the_form_sets_what_the_handshake_says_and_serves_the_logo(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    saved = _post(
        client,
        provider=" Camille ",
        text="The family's shelf.\r\nWelcome.",
        website="https://shelf.example.org",
        account_url="https://shelf.example.org/account",
        icon="new",
        icon_data=_b64(PNG),
    )
    assert saved.status_code == 303, saved.text
    said = client.get(HANDSHAKE).json()["about"]
    assert (said["provider"], said["text"]) == ("Camille", "The family's shelf.\nWelcome.")
    assert said["website"] == {"url": "https://shelf.example.org", "external": True}
    assert said["account_url"] == "https://shelf.example.org/account"
    served = TestClient(client.app).get(said["icon"]["url"])  # nobody signed in, no token
    assert served.status_code == 200 and served.content == PNG
    assert icon_problem(ServerIcon.from_json(said["icon"]), served.content) is None
    page = client.get("/admin/config/about").text
    assert said["icon"]["sha256"] in page and "Camille" in page


def test_the_logo_stays_when_a_text_changes_and_goes_when_asked(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _post(client, icon="new", icon_data=_b64(PNG))
    _post(client, provider="Camille")
    assert client.get(HANDSHAKE).json()["about"]["icon"]["size"] == len(PNG)
    _post(client, provider="Camille", icon="none")
    assert client.get(HANDSHAKE).json()["about"] == {"provider": "Camille"}


def test_only_the_logos_the_settings_can_still_name_are_kept(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _post(client, icon="new", icon_data=_b64(PNG))
    _post(client, icon="new", icon_data=_b64(OTHER))
    assert len(_kept(tmp_path)) == 2  # the one before can be brought back
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/admin/config/about").text)
    assert csrf
    client.post("/admin/config/undo", data={"csrf": csrf.group(1)})
    assert client.get(HANDSHAKE).json()["about"]["icon"]["size"] == len(PNG)
    _post(client, icon="none")
    _post(client, provider="Camille")
    assert _kept(tmp_path) == []


def test_a_refused_form_changes_nothing_and_says_why(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    refused = _post(client, provider="Camille", icon="new", icon_data=_b64(b"<svg/>"))
    assert refused.status_code == 400 and about.NOT_AN_IMAGE in refused.text
    assert 'value="Camille"' in refused.text  # what was typed stays
    refused = _post(client, website="http://shelf.example.org", icon="new", icon_data=_b64(PNG))
    assert refused.status_code == 400
    assert _post(client, icon="new", icon_data="not base64!").status_code == 400
    assert "about" not in client.get(HANDSHAKE).json() and _kept(tmp_path) == []


def test_a_logo_at_the_limit_passes_through_the_form(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    largest = PNG + b"\xff" * (ICON_LIMIT - len(PNG))  # its base64 is all "/", escaped as "%2F"
    assert _post(client, icon="new", icon_data=_b64(largest)).status_code == 303
    assert client.get(HANDSHAKE).json()["about"]["icon"]["size"] == ICON_LIMIT


def test_a_logo_named_by_hand_is_read_from_the_settings_folder_and_a_bad_one_is_left_out(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    (tmp_path / "logo.png").write_bytes(PNG)
    found = about.server_about(About(icon="logo.png"), path)
    assert found is not None and found.icon == PNG
    assert about.server_about(About(icon=str(tmp_path / "logo.png")), path) == found
    for bad in ("missing.png", ".", "config.toml"):
        assert about.server_about(About(icon=bad), path) is None
        left = about.server_about(About(provider="Camille", icon=bad), path)
        assert left is not None and left.icon is None and left.provider == "Camille"
    if hasattr(os, "mkfifo"):
        os.mkfifo(tmp_path / "pipe")
        assert about.server_about(About(icon="pipe"), path) is None


def test_the_backup_holds_the_logo_and_brings_it_back(tmp_path: Path) -> None:
    there, back = tmp_path / "a", tmp_path / "b"
    there.mkdir()
    path = there / "config.toml"
    name = about.keep_icon(path, PNG)
    save(path, Config(uid=new_uid(), about=About(icon=name)))
    assert name in backup.make(there, path, tmp_path / "x.zip")
    assert name in backup.verify(tmp_path / "x.zip")
    assert name in backup.restore(tmp_path / "x.zip", back, back / "config.toml")
    assert about.read_icon(back / "config.toml", load(back / "config.toml").about.icon or "") == PNG
