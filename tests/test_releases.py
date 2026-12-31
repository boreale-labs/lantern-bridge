# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Homebrew from GitHub releases, against a stand-in for GitHub."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from lantern.server.library import MemoryLibrary

from homebrew_host import Host, only, served
from lantern_bridge.config import HomebrewRepo
from lantern_bridge.homebrew_sources import Known
from lantern_bridge.open_source import Risk
from lantern_bridge.releases import (
    HELD_ID,
    HELD_REPOSITORY,
    MAX_ASSET,
    ReleaseError,
    Releases,
    clean_manifest,
    homebrew_id,
    parse_repo,
    pick_asset,
)
from lantern_bridge.upstream import BridgeLibrary

BRICK = {"kind": "brick", "what": "Writes to the internal memory", "protect": "Make a backup first"}
CRASH = {"kind": "crash", "what": "May freeze a game that is loading"}
NRO = b"NRO0" + b"\x00" * 60 + b"homebrew bytes"


def _zip(folder: str = "switch/com.github.someone.tool") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(f"{folder}/tool.nro", b"nro")
        z.writestr(f"{folder}/readme.txt", b"hi")
    return out.getvalue()


class Fake:
    """GitHub, as far as the bridge asks it: one repository, its latest release, its assets."""

    def __init__(self) -> None:
        self.tag = "v1.0.0"
        self.etag = '"one"'
        self.assets: dict[str, bytes] = {"tool.nro": NRO}
        self.manifest: dict[str, Any] | None = None
        self.calls: list[str] = []
        self.status = 200
        self.headers: dict[str, str] = {}
        self.digests: dict[str, str] = {}  # what GitHub announces, when not the file's own
        self.asset_id = 1
        self.redirect = ""  # where the API sends for the repository, once renamed
        self.about: dict[str, Any] = {
            "id": 100,
            "full_name": "someone/tool",
            "archived": False,
            "description": "A tool for the console",
            "license": {"spdx_id": "MIT"},
            "topics": ["switch", "tool"],
            "owner": {"login": "someone", "id": 7},
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        url, path = str(request.url), request.url.path
        self.calls.append(url)
        if self.redirect and path.startswith("/repos/someone/tool"):
            return httpx.Response(301, headers={"location": path.replace("/repos/someone/tool", self.redirect)})
        if self.redirect and path.startswith(self.redirect):
            path = path.replace(self.redirect, "/repos/someone/tool")
        if path.endswith("/releases/latest"):
            if self.status != 200:
                return httpx.Response(self.status, headers=self.headers, json={"message": "no"})
            if request.headers.get("if-none-match") == self.etag:
                return httpx.Response(304)
            assets = dict(self.assets)
            if self.manifest is not None:
                assets["lantern.json"] = json.dumps(self.manifest).encode()
            body = {
                "tag_name": self.tag,
                "draft": False,
                "published_at": "2026-11-01T10:00:00Z",
                "body": "Release notes",
                "assets": [
                    {
                        "name": n,
                        "id": self.asset_id,
                        "size": len(d),
                        "digest": self.digests.get(n, f"sha256:{hashlib.sha256(d).hexdigest()}"),
                        "state": "uploaded",
                        "browser_download_url": f"https://github.com/someone/tool/releases/download/{self.tag}/{n}",
                    }
                    for n, d in assets.items()
                ],
            }
            return httpx.Response(200, json=body, headers={"etag": self.etag})
        if path == "/repos/someone/tool":
            return httpx.Response(200, json=self.about)
        if "/releases/download/" in path:
            name = path.rsplit("/", 1)[1]
            data = self.assets.get(name)
            if data is None and name == "lantern.json" and self.manifest is not None:
                data = json.dumps(self.manifest).encode()
            return httpx.Response(200 if data is not None else 404, content=data or b"")
        return httpx.Response(404)


def _releases(tmp_path: Path, fake: Fake, *repos: HomebrewRepo, library: MemoryLibrary | None = None) -> Releases:
    client = httpx.Client(transport=httpx.MockTransport(fake.handler), follow_redirects=False)
    return Releases(tmp_path, library or MemoryLibrary(), list(repos) or [HomebrewRepo("someone/tool")], client=client)


def test_a_repository_is_given_as_a_name_or_a_github_address() -> None:
    assert parse_repo("someone/tool") == "someone/tool"
    assert parse_repo("https://github.com/someone/tool") == "someone/tool"
    assert parse_repo("https://github.com/someone/tool/releases/tag/v1") == "someone/tool"
    assert parse_repo("https://github.com/someone/tool.git") == "someone/tool"
    for bad in ("", "someone", "http://github.com/a/b", "https://gitlab.com/a/b", "a/b/c/../..", "../x/y", "a b/c"):
        with pytest.raises(ReleaseError):
            parse_repo(bad)


def test_the_id_is_reverse_dns_and_safe() -> None:
    assert homebrew_id("SomeOne/My.Tool") == "com.github.someone.my-tool"
    assert homebrew_id("a/_") == "com.github.a.x"


def test_the_asset_is_the_one_nro_else_the_one_zip_else_the_one_named() -> None:
    a = [{"name": "tool.nro"}, {"name": "src.zip"}]
    assert pick_asset(a, None)["name"] == "tool.nro"
    assert pick_asset([{"name": "pack.zip"}], None)["name"] == "pack.zip"
    assert pick_asset(a, "*.zip")["name"] == "src.zip"
    with pytest.raises(ReleaseError):
        pick_asset([{"name": "a.nro"}, {"name": "b.nro"}], None)  # which one?
    with pytest.raises(ReleaseError):
        pick_asset([{"name": "notes.txt"}], None)
    with pytest.raises(ReleaseError):
        pick_asset(a, "*.nsp")


def test_the_manifest_keeps_known_fields_of_their_type_and_refuses_the_rest() -> None:
    ok = clean_manifest({"id": "com.example.tool", "name": " Tool ", "kind": "tool", "tags": ["a"], "unknown": 1})
    assert ok == {"id": "com.example.tool", "name": "Tool", "kind": "tool", "tags": ["a"]}
    bad: list[object] = [{"id": "Not An Id"}, {"kind": "spaceship"}, {"tags": "a"}, {"name": 3}, []]
    for one in bad:
        with pytest.raises(ReleaseError):
            clean_manifest(one)


def test_a_release_is_downloaded_once_described_and_served(tmp_path: Path) -> None:
    fake, library = Fake(), MemoryLibrary()
    releases = _releases(tmp_path, fake, library=library)
    watch = releases.check(HomebrewRepo("someone/tool"))
    assert watch.error == "" and watch.tag == "v1.0.0" and watch.asset == "tool.nro"
    (entry,) = library.homebrew([])
    assert entry.id == "com.github.someone.tool" and entry.version == "1.0.0" and entry.kind == "app"
    assert entry.name == "tool" and entry.author == "someone" and entry.license == "MIT"
    assert entry.summary == "A tool for the console" and entry.tags == ["switch", "tool"]
    assert entry.source == "https://github.com/someone/tool" and entry.build > 0
    assert entry.package.format == "nro" and entry.package.size == len(NRO)
    assert Path(watch.file).read_bytes() == NRO  # kept under the state folder, by its hash


def test_the_console_a_program_states_is_given_and_one_it_does_not_is_not(tmp_path: Path) -> None:
    fake, library = Fake(), MemoryLibrary(base="/api/lantern")
    head = bytearray(0x200)
    head[4:8] = (0x80).to_bytes(4, "little")  # where MOD0 is
    head[0x10:0x14], head[0x80:0x84] = b"NRO0", b"MOD0"
    head[0x9C:0xA0], head[0xA0:0xA4] = b"OUN0", (2).to_bytes(4, "little")
    fake.assets = {"tool.nro": bytes(head)}
    releases = _releases(tmp_path, fake, library=library)
    watch = releases.check(HomebrewRepo("someone/tool"))
    assert next(iter(library.homebrew(()))).package.consoles == ["switch2"] and watch.row()["consoles"] == ["switch2"]
    fake.tag, fake.etag, fake.assets = "v1.1.0", '"two"', {"tool.nro": NRO}
    watch = releases.check(HomebrewRepo("someone/tool"))
    assert next(iter(library.homebrew(()))).package.consoles is None and watch.row()["consoles"] == []


def test_an_unchanged_release_costs_two_light_reads_and_no_download(tmp_path: Path) -> None:
    fake = Fake()
    releases = _releases(tmp_path, fake)
    repo = HomebrewRepo("someone/tool")
    releases.check(repo)
    before = len(fake.calls)
    releases.check(repo)
    api = "https://api.github.com/repos/someone/tool"
    assert fake.calls[before:] == [api, f"{api}/releases/latest"]  # who it is, then what it released


def test_a_new_release_replaces_the_old_one_and_its_file(tmp_path: Path) -> None:
    fake, library = Fake(), MemoryLibrary()
    releases = _releases(tmp_path, fake, library=library)
    repo = HomebrewRepo("someone/tool")
    first = releases.check(repo).file
    fake.tag, fake.etag, fake.assets = "v1.1.0", '"two"', {"tool.nro": NRO + b"more"}
    watch = releases.check(repo)
    assert watch.tag == "v1.1.0" and library.homebrew([])[0].version == "1.1.0"
    assert Path(first).exists() and Path(watch.file).read_bytes() == NRO + b"more"  # the one before is kept
    fake.tag, fake.etag, fake.assets = "v1.2.0", '"three"', {"tool.nro": NRO + b"again"}
    watch = releases.check(repo)
    assert not Path(first).exists() and watch.previous["tag"] == "v1.1.0"  # only one


def test_what_was_served_is_served_again_after_a_restart_without_a_download(tmp_path: Path) -> None:
    fake = Fake()
    _releases(tmp_path, fake).check(HomebrewRepo("someone/tool"))
    fake.calls.clear()
    library = MemoryLibrary()
    again = _releases(tmp_path, fake, library=library)
    assert [e.id for e in library.homebrew([])] == ["com.github.someone.tool"] and fake.calls == []
    assert again.status()[0]["served"] is True


def test_a_state_of_a_newer_schema_is_not_read_and_not_written_over(tmp_path: Path) -> None:
    (tmp_path / "homebrew").mkdir()
    state = tmp_path / "homebrew" / "state.json"
    state.write_text(json.dumps({"schema": 99, "repos": {"someone/tool": {"tag": "v9"}}, "future": True}))
    fake, library = Fake(), MemoryLibrary()
    releases = _releases(tmp_path, fake, library=library)
    assert releases.watches == {}
    releases.check(HomebrewRepo("someone/tool"))
    assert json.loads(state.read_text())["schema"] == 99  # left as the newer bridge wrote it


def test_what_the_state_holds_beside_what_is_known_is_kept_when_it_is_written(tmp_path: Path) -> None:
    fake = Fake()
    _releases(tmp_path, fake).check(HomebrewRepo("someone/tool"))
    state = tmp_path / "homebrew" / "state.json"
    data = json.loads(state.read_text())
    data["from_a_later_version"] = {"a": 1}
    data["repos"]["someone/tool"]["later_field"] = "kept"
    state.write_text(json.dumps(data))
    _releases(tmp_path, fake).check(HomebrewRepo("someone/tool"))  # read, then written again
    again = json.loads(state.read_text())
    assert again["from_a_later_version"] == {"a": 1} and again["repos"]["someone/tool"]["later_field"] == "kept"


def test_the_manifest_of_the_project_names_it(tmp_path: Path) -> None:
    fake, library = Fake(), MemoryLibrary()
    fake.manifest = {"id": "org.example.cooltool", "name": "Cool Tool", "kind": "emulator", "summary": "Does it"}
    _releases(tmp_path, fake, library=library).check(HomebrewRepo("someone/tool"))
    (entry,) = library.homebrew([])
    assert (entry.id, entry.name, entry.kind, entry.summary) == (
        "org.example.cooltool",
        "Cool Tool",
        "emulator",
        "Does it",
    )


def test_a_bad_manifest_stops_that_repository_with_a_sentence(tmp_path: Path) -> None:
    fake = Fake()
    fake.manifest = {"kind": "spaceship"}
    watch = _releases(tmp_path, fake).check(HomebrewRepo("someone/tool"))
    assert "kind is one of" in watch.error and watch.entry is None


def test_a_zip_carries_its_own_manifest_of_files(tmp_path: Path) -> None:
    fake, library = Fake(), MemoryLibrary()
    fake.assets = {"pack.zip": _zip()}
    _releases(tmp_path, fake, library=library).check(HomebrewRepo("someone/tool", kind="tool"))
    (entry,) = library.homebrew([])
    assert entry.kind == "tool" and entry.package.format == "zip"
    paths = sorted(m.path for m in entry.package.manifest or [])
    assert paths == ["/switch/com.github.someone.tool/readme.txt", "/switch/com.github.someone.tool/tool.nro"]


def test_a_zip_that_writes_outside_the_roots_of_the_platform_is_refused_and_said(tmp_path: Path) -> None:
    fake, library = Fake(), MemoryLibrary()
    fake.assets = {"pack.zip": _zip("switch/tool")}  # the specification keeps a package to /switch/<id>/ and the like
    watch = _releases(tmp_path, fake, library=library).check(HomebrewRepo("someone/tool"))
    assert "outside" in watch.error and "roots" in watch.error and library.homebrew([]) == []


def test_what_goes_wrong_is_said_and_the_next_read_is_later(tmp_path: Path) -> None:
    fake = Fake()
    releases = _releases(tmp_path, fake)
    repo = HomebrewRepo("someone/tool")
    fake.status = 404
    assert "No release was found" in releases.check(repo).error
    fake.status, fake.headers = 403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "0"}
    assert "rate limit" in releases.check(repo).error
    fake.status = 200
    assert releases.check(repo).error == ""


def test_an_asset_off_github_or_too_big_is_refused(tmp_path: Path) -> None:
    fake = Fake()
    releases = _releases(tmp_path, fake)
    with pytest.raises(ReleaseError, match="not on GitHub"):
        releases._download("https://evil.example.org/tool.nro", 100)
    with pytest.raises(ReleaseError, match="not on GitHub"):
        releases._download("http://github.com/a/b/releases/download/v1/x", 100)
    with pytest.raises(ReleaseError, match="not on GitHub"):
        releases._download("https://notgithub.com/x", 100)
    fake.assets = {"tool.nro": b"x" * 500}
    with pytest.raises(ReleaseError, match="bigger"):
        releases._download("https://github.com/someone/tool/releases/download/v1.0.0/tool.nro", 100)
    assert MAX_ASSET >= 1 << 20


def test_the_token_goes_to_the_api_and_only_there(tmp_path: Path) -> None:
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    releases = Releases(tmp_path, MemoryLibrary(), [HomebrewRepo("someone/tool")], token="secret", client=client)
    releases.check(HomebrewRepo("someone/tool"))
    assert seen and all(auth == "Bearer secret" for url, auth in seen if urlsplit(url).hostname == "api.github.com")


OTHER = NRO + b" other"


def _followed(tmp_path: Path, fake: Fake, library: MemoryLibrary | None = None) -> tuple[Releases, HomebrewRepo]:
    releases = _releases(tmp_path, fake, library=library)
    repo = HomebrewRepo("someone/tool")
    assert releases.check(repo).error == ""
    return releases, repo


def _ids(library: MemoryLibrary) -> list[str]:
    return [h.id for h in library.homebrew(())]


def test_a_renamed_repository_is_followed_where_github_sends_and_said(tmp_path: Path) -> None:
    fake = Fake()
    releases, repo = _followed(tmp_path, fake)
    fake.redirect = "/repositories/100"
    fake.about["full_name"] = "someone/better-tool"
    fake.tag, fake.etag, fake.assets = "v2.0.0", '"two"', {"tool.nro": OTHER}
    watch = releases.check(repo)
    assert (watch.error, watch.tag, watch.moved) == ("", "v2.0.0", "someone/better-tool")
    assert releases.renamed() == ["someone/better-tool"]


@pytest.mark.parametrize("target", ["https://evil.example.org/repos/a/b", "http://api.github.com/repos/a/b"])
def test_the_api_redirects_nowhere_else(tmp_path: Path, target: str) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(301, headers={"location": target})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    releases = Releases(tmp_path, MemoryLibrary(), [HomebrewRepo("someone/tool")], token="secret", client=client)
    assert releases.check(HomebrewRepo("someone/tool")).error
    assert seen == ["https://api.github.com/repos/someone/tool"]


@pytest.mark.parametrize("changed", [{"id": 101}, {"owner": {"login": "other", "id": 8}}])
def test_a_repository_created_again_or_given_away_waits_for_a_person(tmp_path: Path, changed: dict[str, Any]) -> None:
    fake = Fake()
    library = MemoryLibrary()
    releases, repo = _followed(tmp_path, fake, library)
    fake.about.update(changed)
    fake.tag, fake.etag, fake.assets = "v2.0.0", '"two"', {"tool.nro": OTHER}
    watch = releases.check(repo)
    assert watch.error == HELD_REPOSITORY and watch.tag == "v1.0.0" and watch.pending
    assert [h.version for h in library.homebrew(())] == ["1.0.0"]
    restarted = _releases(tmp_path, fake, library=MemoryLibrary())  # a restart does not forget
    assert restarted.check(repo).error == HELD_REPOSITORY
    assert not releases.accept("someone/tool", "repository:1:1")  # not what was shown
    assert releases.accept("someone/tool", watch.pending)
    watch = releases.check(repo)
    assert (watch.error, watch.tag, watch.pending) == ("", "v2.0.0", "")


def test_an_archived_repository_is_said(tmp_path: Path) -> None:
    fake = Fake()
    fake.about["archived"] = True
    releases, _ = _followed(tmp_path, fake)
    assert releases.status()[0]["archived"] is True


def test_a_file_replaced_under_the_same_tag_is_read_again_with_a_later_build(tmp_path: Path) -> None:
    fake = Fake()
    library = MemoryLibrary()
    releases, repo = _followed(tmp_path, fake, library)
    build = next(iter(library.homebrew(()))).build
    fake.assets, fake.asset_id, fake.etag = {"tool.nro": OTHER}, 2, '"two"'
    watch = releases.check(repo)
    served = next(iter(library.homebrew(())))
    assert watch.sha256 == hashlib.sha256(OTHER).hexdigest() and served.build and build and served.build > build
    releases.recheck()
    releases.check(repo, force=True)  # read again, the same file: the same build
    assert next(iter(library.homebrew(()))).build == served.build


def test_a_state_written_without_marks_is_judged_by_size_and_digest(tmp_path: Path) -> None:
    fake = Fake()
    releases, repo = _followed(tmp_path, fake)
    watch = releases.watches["someone/tool"]
    watch.mark, watch.repo_id, watch.owner_id, watch.etag = "", 0, 0, ""
    downloads = len([c for c in fake.calls if "/download/" in c])
    assert releases.check(repo).mark and watch.repo_id == 100
    assert len([c for c in fake.calls if "/download/" in c]) == downloads


@pytest.mark.parametrize("digest", ["sha256:" + "0" * 64, None])
def test_a_file_that_is_not_what_github_announces_is_refused(tmp_path: Path, digest: str | None) -> None:
    fake = Fake()
    fake.digests = {"tool.nro": digest or ""}
    releases = _releases(tmp_path, fake)
    if digest is None:  # no digest (an old asset): the size still counts
        assert releases.check(HomebrewRepo("someone/tool")).error == ""
        with pytest.raises(ReleaseError, match="size or its checksum"):
            releases._fetch(
                {"size": 3, "browser_download_url": "https://github.com/a/b/releases/download/v/tool.nro"}, 999
            )
    else:
        assert "size or its checksum" in releases.check(HomebrewRepo("someone/tool")).error


@pytest.mark.parametrize(
    "ident", ["com.github.another.tool", "dev.boreale.tool", "local.s1.tool", "org.example.taken", "org.source.app"]
)
def test_lantern_json_cannot_take_another_id(tmp_path: Path, ident: str) -> None:
    fake = Fake()
    library = MemoryLibrary()
    other = Fake()
    other.manifest = {"id": "org.example.taken"}
    _followed(tmp_path / "other", other, library)
    releases = _releases(tmp_path, fake, library=library)
    releases.foreign = lambda i: i.startswith("org.source.")
    fake.manifest = {"id": ident}
    assert "not this project's" in releases.check(HomebrewRepo("someone/tool")).error
    assert ident not in _ids(library) or ident == "org.example.taken"


def test_another_id_from_one_release_to_the_next_waits_for_a_person(tmp_path: Path) -> None:
    fake = Fake()
    library = BridgeLibrary(base="/api/lantern")
    releases, repo = _followed(tmp_path, fake, library)
    first = _ids(library)
    fake.tag, fake.etag, fake.manifest = "v2.0.0", '"two"', {"id": "org.example.renamed"}
    watch = releases.check(repo)
    assert watch.error == HELD_ID and _ids(library) == first
    assert releases.accept("someone/tool", "id:org.example.renamed")
    assert releases.check(repo).error == "" and _ids(library) == ["org.example.renamed"]
    fake.tag, fake.etag, fake.manifest = "v3.0.0", '"three"', None  # a release without lantern.json keeps it
    assert releases.check(repo).error == "" and _ids(library) == ["org.example.renamed"]


# -- the risks the homebrew sources know of a project --


def _known(tmp_path: Path, *risks: dict[str, str], number: int = 100) -> tuple[Any, Any, Any]:
    """A source that lists the project of the stand-in, with those risks."""
    host = Host()
    repository = {"id": number, "url": "https://github.com/someone/tool"}
    host.app("lamp", repository=repository, risks=list(risks))
    host.publish()
    sources, library = served(tmp_path, host)
    sources.pass_()
    return host, sources, library


def _weighing(tmp_path: Path, fake: Fake, sources: Any, library: Any) -> tuple[Releases, list[tuple[Any, ...]]]:
    releases = _releases(tmp_path, fake, library=library)
    said: list[tuple[Any, ...]] = []
    releases.risks_of = sources.risks_of
    releases.event = lambda *a, **k: said.append(a)
    assert releases.check(releases.repos[0]).error == ""
    return releases, said


def test_a_followed_repository_says_the_risks_a_source_knows(tmp_path: Path) -> None:
    _, sources, library = _known(tmp_path, CRASH)
    releases, said = _weighing(tmp_path, Fake(), sources, library)
    (entry,) = library.homebrew(())
    assert entry.summary == "Can crash. A tool for the console"
    assert entry.description.startswith("KNOWN RISKS\n- Can crash. May freeze a game")
    assert entry.description.endswith("Release notes") and not said
    assert releases.status()[0]["risks"][0]["kind"] == "crash"


@pytest.mark.parametrize("number", [100, 999])  # recognised by GitHub's number, or by its name alone
def test_a_grave_risk_withdraws_a_followed_repository_until_accepted(tmp_path: Path, number: int) -> None:
    _, sources, library = _known(tmp_path, BRICK, number=number)
    releases, said = _weighing(tmp_path, Fake(), sources, library)
    assert not list(library.homebrew(()))
    assert releases.status()[0]["held"] == "brick" and releases.status()[0]["served"] is False
    assert said == [("homebrew_held", "com.github.someone.tool", "brick")]
    releases.weigh()
    assert len(said) == 1  # said once
    assert not releases.accept("someone/tool", "risk:security")
    assert releases.accept("someone/tool", "risk:brick")
    (entry,) = library.homebrew(())
    assert entry.summary.startswith("Can brick the console. ") and releases.status()[0]["held"] == ""


def test_a_risk_accepted_by_choosing_in_the_source_is_not_asked_again(tmp_path: Path) -> None:
    host = Host()
    host.app("lamp", repository={"id": 100, "url": "https://github.com/someone/tool"}, risks=[BRICK])
    host.publish()
    sources, library = served(tmp_path, host)
    sources.pass_()
    sources.choose(only(sources).key, "lamp")
    _, said = _weighing(tmp_path, Fake(), sources, library)
    assert [e.id for e in library.homebrew(())] == ["com.github.someone.tool"] and not said


def test_a_risk_that_appears_withdraws_what_is_served_and_a_restart_remembers_it(tmp_path: Path) -> None:
    host, sources, library = _known(tmp_path)
    releases, said = _weighing(tmp_path, Fake(), sources, library)
    assert len(list(library.homebrew(()))) == 1
    host.app("lamp", repository={"id": 100, "url": "https://github.com/someone/tool"}, risks=[BRICK])
    host.publish()
    sources.recheck()
    sources.pass_()
    releases.weigh()
    assert not list(library.homebrew(())) and len(said) == 1
    other = BridgeLibrary(base="/api/lantern")
    assert _releases(tmp_path, Fake(), library=other).status()[0]["held"] == "brick"
    assert not list(other.homebrew(()))


def test_a_source_that_does_not_answer_keeps_what_it_said(tmp_path: Path) -> None:
    host, sources, library = _known(tmp_path, BRICK)
    releases, _ = _weighing(tmp_path, Fake(), sources, library)
    for copy in only(sources).folder.glob("app-*.json"):
        copy.unlink()
    host.answer = lambda request, address: httpx.Response(503)
    releases.weigh()
    assert releases.status()[0]["held"] == "brick"


# -- going back ---------------------------------------------------------------------------------------------


def _two_versions(tmp_path: Path, library: MemoryLibrary) -> tuple[Releases, HomebrewRepo, Fake]:
    fake = Fake()
    releases, repo = _followed(tmp_path, fake, library)
    fake.tag, fake.etag, fake.assets = "v1.1.0", '"two"', {"tool.nro": OTHER}
    assert releases.check(repo).error == ""
    return releases, repo, fake


def _served(library: MemoryLibrary) -> tuple[str, int]:
    (entry,) = library.homebrew(())
    return entry.version or "", entry.build or 0


def test_going_back_serves_the_version_before_with_a_later_build_and_holds_it_there(tmp_path: Path) -> None:
    library = MemoryLibrary()
    releases, repo, fake = _two_versions(tmp_path, library)
    _, newest = _served(library)
    row = releases.status()[0]
    assert (row["previous"], row["frozen"]) == ("v1.0.0", False)
    assert not releases.go_back("someone/tool", "0" * 64)  # not what was shown
    assert releases.go_back("someone/tool", row["previous_sha256"])
    version, build = _served(library)
    assert version == "1.0.0" and build > newest
    assert not releases.go_back("someone/tool", releases.status()[0]["previous_sha256"])
    fake.tag, fake.etag, fake.assets = "v1.2.0", '"three"', {"tool.nro": NRO + b"again"}
    before = len(fake.calls)
    releases.recheck()
    assert releases.check(repo).tag == "v1.0.0"
    assert fake.calls[before:] == ["https://api.github.com/repos/someone/tool"]  # nothing of its releases
    library = MemoryLibrary()
    restarted = _releases(tmp_path, fake, library=library)  # a restart does not forget
    assert _served(library) == ("1.0.0", build) and restarted.status()[0]["frozen"] is True
    assert restarted.follow("someone/tool") and not restarted.follow("someone/tool")
    version, followed = _served(library)
    assert version == "1.1.0" and followed > build
    watch = restarted.check(repo)
    version, latest = _served(library)
    assert (watch.tag, version, watch.previous["tag"]) == ("v1.2.0", "1.2.0", "v1.1.0") and latest > followed


@pytest.mark.parametrize("risk_stays", [True, False])
def test_a_version_a_grave_risk_took_off_is_never_gone_back_to(tmp_path: Path, risk_stays: bool) -> None:
    library = BridgeLibrary(base="/api/lantern")
    _, sources, _ = _known(tmp_path, CRASH)
    releases, _ = _weighing(tmp_path, Fake(), sources, library)
    fake = Fake()
    releases = _releases(tmp_path, fake, library=library)
    found: dict[str, Any] = {}
    releases.risks_of = lambda names, number: (dict(found), set())
    repo = HomebrewRepo("someone/tool")
    releases.check(repo)
    found["s"] = Known((Risk("brick", "Writes to the internal memory"),), frozenset())
    releases.check(repo)
    assert releases.status()[0]["held"] == "brick"
    if not risk_stays:
        found.clear()  # the source drops it as the fixed release comes
    fake.tag, fake.etag, fake.assets = "v1.1.0", '"two"', {"tool.nro": OTHER}
    watch = releases.check(repo)
    assert watch.tag == "v1.1.0" and watch.previous == {} and releases.status()[0]["previous"] == ""


def test_a_version_held_onto_that_a_risk_takes_off_does_not_come_back_by_itself(tmp_path: Path) -> None:
    library = BridgeLibrary(base="/api/lantern")
    releases, repo, _ = _two_versions(tmp_path, library)
    found: dict[str, Any] = {}
    releases.risks_of = lambda names, number: (dict(found), set())
    assert releases.go_back("someone/tool", releases.status()[0]["previous_sha256"])
    found["s"] = Known((Risk("brick", "Writes to the internal memory"),), frozenset())
    releases.check(repo)
    assert not library.homebrew(())
    found.clear()
    releases.check(repo)
    assert not library.homebrew(()) and releases.status()[0]["served"] is False
    assert releases.follow("someone/tool")
    assert _served(library)[0] == "1.1.0" and releases.status()[0]["previous"] == ""


# -- waiting for a person -----------------------------------------------------------------------------------


def _asking(tmp_path: Path, library: MemoryLibrary) -> tuple[Releases, HomebrewRepo, Fake, list[tuple[Any, ...]]]:
    fake, repo = Fake(), HomebrewRepo("someone/tool", approve=True)
    releases = _releases(tmp_path, fake, repo, library=library)
    said: list[tuple[Any, ...]] = []
    releases.event = lambda *line: said.append(line)
    assert releases.check(repo).error == ""
    releases.announce()
    fake.tag, fake.etag, fake.assets = "v1.1.0", '"two"', {"tool.nro": OTHER}
    assert releases.check(repo).error == ""
    releases.announce()
    return releases, repo, fake, said


def test_a_new_release_waits_for_a_person_and_the_consoles_keep_theirs(tmp_path: Path) -> None:
    library = MemoryLibrary()
    releases, repo, fake, said = _asking(tmp_path, library)
    version, build = _served(library)
    assert version == "1.0.0"  # the first release did not wait, the second does
    row = releases.status()[0]
    assert (row["tag"], row["waiting"], row["previous"]) == ("v1.0.0", "1.1.0", "")
    assert said == [("homebrew_waiting", "com.github.someone.tool", "1.1.0")]

    fake.etag = '"two, downloaded once more"'  # GitHub counts the downloads: the answer moves, the file does not
    before = len(fake.calls)
    releases.check(repo)
    releases.announce()
    assert not [url for url in fake.calls[before:] if "/download/" in url] and len(said) == 1

    library = MemoryLibrary()
    restarted = _releases(tmp_path, fake, repo, library=library)
    assert _served(library) == ("1.0.0", build) and restarted.status()[0]["waiting"] == "1.1.0"
    assert not restarted.approve("someone/tool", "0" * 64)  # not what was shown
    shown = restarted.status()[0]["waiting_sha256"]
    assert restarted.approve("someone/tool", shown) and not restarted.approve("someone/tool", shown)
    version, later = _served(library)
    row = restarted.status()[0]
    assert version == "1.1.0" and later > build
    assert (row["tag"], row["waiting"], row["previous"]) == ("v1.1.0", "", "v1.0.0")


def test_a_release_taken_back_waits_no_longer(tmp_path: Path) -> None:
    library = MemoryLibrary()
    releases, repo, fake, _ = _asking(tmp_path, library)
    waited = Path(releases.watches["someone/tool"].waiting["file"])
    fake.tag, fake.etag, fake.assets = "v1.0.0", '"back"', {"tool.nro": NRO}
    releases.check(repo)
    assert releases.status()[0]["waiting"] == "" and not waited.exists() and _served(library)[0] == "1.0.0"


def test_a_repository_that_no_longer_asks_serves_what_waited(tmp_path: Path) -> None:
    _, _, fake, _ = _asking(tmp_path, MemoryLibrary())
    library = MemoryLibrary()
    releases = _releases(tmp_path, fake, HomebrewRepo("someone/tool"), library=library)
    assert _served(library)[0] == "1.1.0" and releases.status()[0]["waiting"] == ""
