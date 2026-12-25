"""A page that cannot be shown: said as a page to a browser, in plain words to anything else."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.admin import words
from lantern_bridge.admin.i18n import FR
from test_admin import _admin, _client

BROWSER = {"accept": "text/html,application/xhtml+xml"}


def test_a_page_that_does_not_exist_is_said_in_the_frame_of_who_is_signed_in(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    page = client.get("/admin/nowhere", headers=BROWSER)
    assert page.status_code == 404 and page.headers["content-type"].startswith("text/html")
    assert 'id="menu"' in page.text and "<h1" in page.text and "app.css" in page.text


def test_without_a_session_the_page_stands_alone_and_asks_for_no_file(tmp_path: Path) -> None:
    client = _client(tmp_path, sources=True)
    for path in ("/admin/nowhere", "/account/nowhere"):
        page = client.get(path, headers=BROWSER)
        assert page.status_code == 404 and "<h1" in page.text and 'id="menu"' not in page.text
        assert "app.css" not in page.text and "default-src 'none'" in page.headers["content-security-policy"]


def test_a_browser_finds_the_icon_it_asks_for_by_itself(tmp_path: Path) -> None:
    icon = _client(tmp_path, host="203.0.113.7").get("/favicon.ico")
    assert icon.status_code == 200 and icon.headers["content-type"] == "image/svg+xml" and b"<svg" in icon.content


def test_a_script_and_the_protocol_keep_their_plain_answers(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    assert "<html" not in client.get("/admin/nowhere", headers={"accept": "*/*"}).text
    answer = client.get("/api/lantern/v1/nowhere", headers=BROWSER)
    assert answer.status_code == 404 and "<html" not in answer.text


def test_a_page_that_fails_says_nothing_of_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _admin(_client(tmp_path, sources=True))

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("a secret of the server")

    monkeypatch.setattr("lantern_bridge.admin.Admin.page", broken)
    quiet = TestClient(client.app, raise_server_exceptions=False, cookies=client.cookies, client=("127.0.0.1", 50000))
    page = quiet.get("/admin/", headers=BROWSER)
    assert page.status_code == 500 and "Its logs say why." in page.text
    assert "secret" not in page.text and "app.css" not in page.text


def test_why_a_source_is_not_read_is_said_in_the_words_of_the_pages() -> None:
    assert words.why("the shop answered 401", str) == "It refuses the login: check it."
    assert words.why("the shop answered 503", str) == "It answers with an error."
    assert words.why("gone", str) == ""  # nothing better than its own words
    assert FR["It refuses the login: check it."] in words.why("the shop answered 403", lambda text: FR[text])


def test_a_share_is_written_as_its_language_does() -> None:
    assert words.percent(67) == "67%"
    assert words.percent(67, "fr") == "67\u202f%" or words.percent(67, "fr") == "67\u00a0%"
