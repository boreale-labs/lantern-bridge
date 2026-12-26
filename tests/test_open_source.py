# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The open format of a homebrew source: what is taken of its files, and which addresses are called."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from homebrew_host import HOUSE, INTERNET, SOURCE, Host, dump, nro
from lantern_bridge import open_source
from lantern_bridge.open_source import Different, Fetcher, NewerSchema, SourceError


def _entry(**more: object) -> bytes:
    said = {"schema": 1, "id": "org.example.homebrew", "name": "Example", "lists": [], "sheets": "app/{id}.json"}
    return dump({**said, **more})


def _sheet(**more: object) -> open_source.Sheet:
    said = {"schema": 1, "id": "paper-lamp", "name": "Paper Lamp", "summary": "A light", "files": []}
    return open_source.sheet(dump({**said, **more}), "paper-lamp")


def test_a_source_of_a_newer_schema_is_absent_and_one_without_is_not_a_source() -> None:
    with pytest.raises(NewerSchema):
        open_source.source(_entry(schema=2))
    for wrong in (
        b"<html>",
        b"[]",
        b"{}",
        _entry(schema=True),
        _entry(schema="1"),
        _entry(id="Lamp"),
        _entry(sheets="x"),
    ):
        with pytest.raises(SourceError):
            open_source.source(wrong)


def test_what_is_not_known_is_skipped_and_what_is_wrong_is_left_out() -> None:
    lists = [
        {"console": "switch", "file": "a.json", "sha256": "0" * 64, "count": 3, "later": True},
        {"console": "switch2", "file": "../out.json"},
        {"console": "toaster", "file": "t.json", "count": 9},
        "nothing",
    ]
    said = open_source.source(
        _entry(lists=lists, home="http://example.org", moved="javascript:x", pictures="../../", new=1)
    )
    assert [(one.console, one.count) for one in said.lists] == [("switch", 3), ("toaster", 9)]
    assert said.count() == 3 and said.home is None and said.moved is None and said.pictures == "../../"


@pytest.mark.parametrize(
    "place", ["", "../../", "pictures/", "https://pictures.example.org/", "https://example.org/a/"]
)
def test_the_pictures_are_in_a_folder_of_the_source_or_at_an_https_address(place: str) -> None:
    said = open_source.source(_entry(pictures=place))
    assert said.pictures == place and said.elsewhere == place.startswith("https://")


@pytest.mark.parametrize(
    "place",
    [
        7,
        "/pictures/",
        "pictures",
        "http://pictures.example.org/",
        "//pictures.example.org/",
        "https://pictures.example.org",
        "https://pictures.example.org/a",
        "https://someone@pictures.example.org/",
        "https://pictures.example.org/?a=1/",
        "https://pictures.example.org/#a/",
        "https://pictures.example.org/a b/",
        "https://pictures.example.org/" + "a" * 200 + "/",
        "ftp://pictures.example.org/",
    ],
)
def test_a_place_for_the_pictures_that_is_not_one_is_as_if_nothing_was_said(place: object) -> None:
    said = open_source.source(_entry(pictures=place))
    assert said.pictures == "" and not said.elsewhere


def test_the_texts_of_a_console_have_a_path_only_when_the_source_groups_them() -> None:
    said = open_source.source(
        _entry(languages=["fr"], texts="text/{language}/{file}", sheet_texts="text/{language}/sheets-{console}.json")
    )
    assert said.sheets_translated("fr", "switch") == "text/fr/sheets-switch.json"
    assert said.sheets_translated("de", "switch") is None
    assert said.translated("fr", "apps-switch.json") == "text/fr/apps-switch.json"
    assert open_source.source(_entry(languages=["fr"], texts="text/{language}/{file}")).sheet_texts is None


@pytest.mark.parametrize(
    "path",
    [
        "text/{language}/sheets.json",
        "text/sheets-{console}.json",
        "../{language}/{console}.json",
        "/{language}/{console}",
        3,
    ],
)
def test_a_path_of_grouped_texts_that_is_not_one_is_as_if_the_source_did_not_group_them(path: object) -> None:
    said = open_source.source(_entry(languages=["fr"], texts="text/{language}/{file}", sheet_texts=path))
    assert said.sheet_texts is None and said.sheets_translated("fr", "switch") is None


@pytest.mark.parametrize("path", ["/a", "../a", "a/../b", "a//b", "C:/a", "a\\b", "", "a\x00b", "a?b", None, 3])
def test_a_path_that_leaves_its_folder_is_none(path: object) -> None:
    assert open_source.inner(path) is None


@pytest.mark.parametrize(
    "address",
    [
        "http://example.org/a",
        "https://user:word@example.org/",
        "ftp://example.org",
        "https://",
        "https://a b/",
        'https://a/"x',
        7,
    ],
)
def test_an_address_is_https_without_a_login_or_nothing(address: object) -> None:
    assert open_source.secure(address) is None


def test_the_address_of_a_source_is_completed() -> None:
    assert open_source.typed("homebrew.example.org") == "https://homebrew.example.org/source.json"
    assert open_source.typed(" https://example.org/api/1/ ") == "https://example.org/api/1/source.json"
    assert open_source.typed(SOURCE) == SOURCE
    for wrong in ("", "http://example.org/source.json", "https://example.org/source.json?a=1", "file:///etc/passwd"):
        with pytest.raises(SourceError):
            open_source.typed(wrong)


def test_risks_come_gravest_first_and_silence_is_not_an_empty_list() -> None:
    crash, later, brick = ({"kind": kind, "what": f"{kind} it"} for kind in ("crash", "noise", "brick"))
    said = _sheet(risks=[crash, later, brick, {"kind": "crash"}])
    assert [risk.kind for risk in said.risks or ()] == ["brick", "crash", "noise"] and said.grave == {"brick"}
    assert _sheet().risks is None and _sheet(risks=[]).risks == ()
    assert _sheet(risks=[{"what": "no kind"}]).risks is None  # something was said, and could not be read: not "none"


def test_a_text_is_one_line_without_what_turns_it_around() -> None:
    said = _sheet(name="Paper\u202e\n Lamp\x07", summary="x" * 500)
    assert said.name == "Paper Lamp" and len(said.summary) == 200 and said.summary.endswith("…")


def test_a_way_to_install_that_is_not_known_is_no_way() -> None:
    def how(install: object) -> object:
        return (
            open_source.sheet(
                dump(
                    {
                        "schema": 1,
                        "id": "a",
                        "name": "A",
                        "summary": "a",
                        "files": [{"console": "switch", "version": "1", "install": install}],
                    }
                ),
                "a",
            )
            .files[0]
            .install
        )

    assert how({"how": "file", "to": "switch/a.nro"}) == open_source.Install("file", "switch/a.nro")
    assert how({"how": "archive", "from": "A-1/", "take": ["switch/"]}) == open_source.Install(
        "archive", "", "A-1/", ("switch/",)
    )
    for wrong in (
        None,
        {"how": "magic"},
        {"how": "file", "to": "../a"},
        {"how": "archive", "from": "A"},
        {"how": "archive", "take": []},
    ):
        assert how(wrong) is None


def test_links_are_read_with_their_alternatives_and_the_older_names() -> None:
    said = _sheet(
        links={
            "needs": [
                {"any": [{"id": "tesla"}, {"id": "ultra"}]},
                {"name": "Atmosphère"},
                {"url": "https://x.example"},
            ],
            "Odd!": [{"id": "a"}],
        },
        goes_with=["tide-clock", "Not An Id"],
        replaced_by={"name": "New Lamp", "url": "https://example.org/new"},
    )
    assert [one.id for one in said.links["needs"][0].any] == ["tesla", "ultra"] and said.links["needs"][
        1
    ].name == "Atmosphère"
    assert len(said.links["needs"]) == 2 and "Odd!" not in said.links
    assert [one.id for one in said.links["works_with"]] == ["tide-clock"]
    assert said.links["replacements"][0].url == "https://example.org/new"


def test_a_nested_or_broken_file_is_an_error_and_not_a_crash() -> None:
    for raw in (b"[" * 100_000, b"\xff\xfe", b'{"schema":1'):
        with pytest.raises(SourceError):
            open_source.rows(raw, "switch")


# -- the network ----------------------------------------------------------------------------------------------------


def _fetch(host: Host, address: str = SOURCE, own: str | None = None, most: int = 1000) -> open_source.Answer:
    fetcher = host.fetcher()
    try:
        return fetcher.get(address, most, own=own)
    finally:
        fetcher.close()


def _host() -> Host:
    host = Host()
    host.pages[SOURCE] = b"{}"
    return host


def test_the_call_goes_to_the_address_that_was_judged_under_the_name_that_was_asked() -> None:
    host, seen = _host(), []

    def look(request: httpx.Request, address: str) -> None:
        seen.append((request.url.host, request.headers["host"], request.extensions["sni_hostname"]))

    host.answer = look
    assert _fetch(host).data == b"{}"
    assert seen == [(INTERNET, "homebrew.example.org", "homebrew.example.org")]


@pytest.mark.parametrize("place", [HOUSE, "127.0.0.1", "10.0.0.8", "::1", "100.64.3.2"])
def test_a_machine_of_the_house_is_called_only_when_the_operator_agreed_to_it(place: str) -> None:
    host = _host()
    host.places["homebrew.example.org"] = [place]
    with pytest.raises(SourceError, match="your own network"):
        _fetch(host)
    assert not host.asked
    assert _fetch(host, own="homebrew.example.org").data == b"{}"


def test_an_address_of_a_cloud_s_secrets_is_never_called_agreed_or_not() -> None:
    host = _host()
    host.places["homebrew.example.org"] = ["169.254.169.254"]
    for own in (None, "homebrew.example.org"):
        with pytest.raises(SourceError, match="leads nowhere"):
            _fetch(host, own=own)
    assert not host.asked


@pytest.mark.parametrize(
    "to", ["http://homebrew.example.org/a", "https://inside.example.org/", "https://[::1]/", "file:///etc/passwd"]
)
def test_a_redirect_is_judged_like_any_address(to: str) -> None:
    host = _host()
    host.places |= {"inside.example.org": [HOUSE], "::1": ["::1"]}
    host.answer = lambda request, address: httpx.Response(302, headers={"location": to}) if address == SOURCE else None
    with pytest.raises(SourceError):
        _fetch(host, own="homebrew.example.org")
    assert list(host.asked) == [SOURCE]


def test_redirects_end() -> None:
    host = _host()
    host.answer = lambda request, address: httpx.Response(302, headers={"location": SOURCE})
    with pytest.raises(SourceError, match="too many times"):
        _fetch(host)


def test_an_answer_is_bounded_and_one_that_hides_its_size_is_refused() -> None:
    host = _host()
    host.pages[SOURCE] = b"x" * 5000
    with pytest.raises(SourceError, match="bigger"):
        _fetch(host)
    host.answer = lambda request, address: httpx.Response(
        200, stream=httpx.ByteStream(b"x"), headers={"content-encoding": "br"}
    )
    with pytest.raises(SourceError, match="bigger"):
        _fetch(host)


def test_what_goes_wrong_is_said_in_a_sentence_without_the_address() -> None:
    host = _host()
    for status, said in ((404, "404"), (500, "answered 500")):
        host.answer = lambda request, address, status=status: httpx.Response(status)  # type: ignore[misc]
        with pytest.raises(SourceError, match=said):
            _fetch(host)

    def cut(request: httpx.Request, address: str) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    host.answer = cut
    with pytest.raises(SourceError, match="too long"):
        _fetch(host)
    lost = Fetcher(
        resolve=lambda name, port: (_ for _ in ()).throw(OSError()), transport=httpx.MockTransport(host.handle)
    )
    with pytest.raises(SourceError, match="was not found"):
        lost.get(SOURCE, 10)


def test_behind_a_proxy_only_a_name_of_the_internet_is_called(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(open_source, "_goes_through_a_proxy", lambda: True)
    fetcher = Fetcher()
    fetcher.http = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"ok")))
    assert fetcher.get(SOURCE, 10).data == b"ok"
    for address in (
        "https://192.168.1.4/a",
        "https://localhost/a",
        "https://nas/a",
        "https://nas.local/a",
        "https://[::1]/",
    ):
        with pytest.raises(SourceError, match="your own network"):
            fetcher.get(address, 10)
    assert fetcher.get("https://nas.local/a", 10, own="nas.local").data == b"ok"


def test_a_file_is_kept_only_when_it_is_the_one_described(tmp_path: Path) -> None:
    host, data, target = Host(), nro(), tmp_path / "files" / "lamp"
    host.pages["https://files.example.org/lamp.nro"] = data
    fetcher, digest = host.fetcher(), hashlib.sha256(data).hexdigest()
    for size, sha256 in ((len(data) - 1, digest), (len(data) + 1, digest), (len(data), "0" * 64)):
        with pytest.raises(Different):
            fetcher.save("https://files.example.org/lamp.nro", target, size=size, sha256=sha256)
        assert not target.parent.exists() or not list(target.parent.iterdir())
    fetcher.save("https://files.example.org/lamp.nro", target, size=len(data), sha256=digest)
    assert target.read_bytes() == data and [one.name for one in target.parent.iterdir()] == ["lamp"]


def test_a_download_ends_when_the_bridge_stops(tmp_path: Path) -> None:
    host = Host()
    host.pages["https://files.example.org/lamp.nro"] = b"x" * (1 << 20)
    fetcher = Fetcher(stopped=lambda: True, resolve=host.resolve, transport=httpx.MockTransport(host.handle))
    with pytest.raises(SourceError, match="stopping"):
        fetcher.save("https://files.example.org/lamp.nro", tmp_path / "lamp", size=1 << 20, sha256="0" * 64)
    assert not list(tmp_path.iterdir())


def test_the_example_of_the_format_is_read() -> None:
    row = {
        "id": "paper-lamp",
        "rev": "0" * 16,
        "name": "Paper Lamp",
        "summary": "A light",
        "version": "1.2.0",
        "installs": True,
    }
    found = open_source.rows(
        dump({"schema": 1, "console": "switch", "apps": [row, row, {**row, "id": "../x"}, 3]}), "switch"
    )
    assert [one.id for one in found] == ["paper-lamp"] and found[0].quality == 0
    assert open_source.translations(
        json.dumps({"schema": 1, "summaries": {"a": "b", "c": 3}}).encode(), "summaries"
    ) == {"a": "b"}
    assert open_source.translations(b"nothing", "texts") == {}
