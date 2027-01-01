# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Acting on the library through the API: who may, what is asked again before it is done, and what asking twice does."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx2
import pytest

from lantern_bridge import actions
from lantern_bridge.api import BASE, writing
from lantern_bridge.api.rights import BRIDGE_RIGHTS, MEMBER_RIGHTS
from lantern_bridge.api.routes import MOST_BODY
from lantern_bridge.compress import KEEP, Compressor, QueueFull
from lantern_bridge.config import ApiPlan, FolderSource, HomebrewRepo, TinfoilSource, load, save
from lantern_bridge.sources.tinfoil import CertificateBlocked, Outdated, UpstreamError
from test_account_pages import _bridge
from test_api_reading import MOSS, TIDE, _bearer, _client, _member
from test_compress import tool as tool  # noqa: PLC0414 (the stand-in for nsz)

UPDATE = "Moss Garden [0100ABCD00020800][v65536].nsp"
FIRST = "Moss Garden [0100ABCD00020000][v0].nsp"
DLC = "Moss Garden DLC [0100ABCD00021001][v0].nsp"
FILE = "/library/files/f_0000000000000000"
REPO = "/library/homebrew/repositories/example/tool"
BREW = "/library/homebrew/sources/0123456789abcdef/homebrew"
#: Every address that acts: the right it asks for, and a body it takes.
WRITES: dict[tuple[str, str], tuple[str, dict[str, Any] | None]] = {
    ("POST", "/sources/read"): ("sources.scan", None),
    ("POST", "/sources/open/read"): ("sources.scan", None),
    ("POST", "/sources/open/test"): ("sources.scan", None),
    ("POST", "/sources/open/rehash"): ("sources.hash", {"confirm": "open"}),
    ("POST", "/library/rehash"): ("sources.hash", {"titles": [MOSS]}),
    ("DELETE", f"{FILE}?confirm=x"): ("files.delete", None),
    ("POST", f"{FILE}/convert"): ("library.convert", {}),
    ("POST", "/tasks/1/cancel"): ("library.convert", None),
    ("PUT", f"{FILE}/game"): ("library.match", {"kind": "base", "game": MOSS, "size": 1}),
    ("DELETE", f"{FILE}/game"): ("library.match", None),
    ("PUT", REPO): ("homebrew.write", {}),
    ("DELETE", REPO): ("homebrew.write", None),
    ("POST", "/library/homebrew/check"): ("sources.scan", None),
    ("PUT", f"{BREW}/lamp"): ("homebrew.write", {}),
    ("DELETE", f"{BREW}/lamp"): ("homebrew.write", None),
    ("PUT", f"/cache/pins/{MOSS}"): ("library.pin", None),
    ("DELETE", f"/cache/pins/{MOSS}"): ("library.pin", None),
    ("POST", "/cache/read"): ("sources.scan", None),
}


def _open(tmp_path: Path, **settings: Any) -> Any:
    """A bridge with a folder open to changes and one that is not."""
    first, second = tmp_path / "games", tmp_path / "private place"
    for folder in (first, second):
        folder.mkdir(exist_ok=True)
    (first / UPDATE).write_bytes(b"update")
    (first / DLC).write_bytes(b"addon")
    (first / "mystery.nsp").write_bytes(b"?")
    (second / f"Calm Tide [{TIDE}][v0].nsp").write_bytes(b"tide")
    app = _bridge(
        tmp_path,
        sources=[FolderSource("open", first, writable=True), FolderSource("closed", second)],
        api=ApiPlan(True, True, tuple(MEMBER_RIGHTS)),
        **settings,
    )
    app.state.runtime.cycle(batch=50)
    return app


def _do(app: Any, method: str, path: str, body: Any = None, *rights: str, status: int = 200, **how: Any) -> Any:
    answer = _client(app).request(
        method,
        BASE + path,
        headers=_bearer(app, *(rights or BRIDGE_RIGHTS)),
        **({"json": body} if body is not None else {}),
        **how,
    )
    assert answer.status_code == status, answer.text
    return answer.json()


def _files(app: Any, title: str = MOSS) -> dict[str, dict[str, Any]]:
    return {f["name"]: f for f in _do(app, "GET", f"/library/titles/{title}")["files"]}


def _journal(app: Any, kind: str) -> list[tuple[str, str, bool]]:
    found = [e for e in app.state.runtime.history.events(100) if e.kind == kind]
    return [(e.subject, e.detail, e.actor.startswith("API: Script")) for e in found]


# -- who may act ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("call", WRITES)
def test_each_asks_for_its_right_and_is_closed_to_members(tmp_path: Path, call: tuple[str, str]) -> None:
    app, (right, body) = _open(tmp_path), WRITES[call]
    before = {p.name for p in (tmp_path / "games").iterdir()}
    lines = app.state.runtime.history.count_events()
    client, (method, path) = _client(app), call

    def ask(headers: dict[str, str]) -> httpx2.Response:
        answer: httpx2.Response = client.request(method, BASE + path, headers=headers, json=body)
        return answer

    assert ask({}).status_code == 401
    refused = ask(_bearer(app, *(r for r in BRIDGE_RIGHTS if r != right)))
    assert refused.status_code == 403 and right in refused.json()["detail"]
    assert ask(_member(app)).status_code == 403
    assert {p.name for p in (tmp_path / "games").iterdir()} == before
    # nothing was done: the only line is the refusal of the token that lacks the right
    assert app.state.runtime.history.count_events() == lines + 1
    assert ask(_bearer(app, right)).status_code in (200, 202, 404)


def test_a_body_is_bounded_and_a_word_nobody_knows_is_refused(tmp_path: Path) -> None:
    app = _open(tmp_path)
    assert _do(app, "POST", "/library/rehash", {"titles": ["x" * MOST_BODY]}, status=413)["code"] == "too_large"
    assert "delete_orignal" in _do(app, "POST", f"{FILE}/convert", {"delete_orignal": True}, status=400)["detail"]
    answer = _client(app).post(
        f"{BASE}/library/rehash",
        content=b'{"titles": ["a"]}',
        headers=_bearer(app, *BRIDGE_RIGHTS) | {"Content-Type": "text/plain"},
    )
    assert answer.status_code == 400


# -- the sources ---------------------------------------------------------------------------------------


def test_the_sources_are_read_again_once_for_two_that_ask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _open(tmp_path)
    runtime = app.state.runtime
    runtime._scanned_at = 1.0
    assert _do(app, "POST", "/sources/open/read", status=202) == {"schema": 1, "source": "open"}
    assert runtime._scanned_at is None
    runtime._scanned_at = 1.0
    _do(app, "POST", "/sources/open/read", status=202)
    assert runtime._scanned_at == 1.0 and _journal(app, "read_again") == [("open", "", True)]
    monkeypatch.setattr(actions, "AGAIN", 0.0)
    _do(app, "POST", "/sources/read", status=202)
    assert runtime._scanned_at is None and _journal(app, "read_again")[0] == ("", "", True)
    assert _do(app, "POST", "/sources/nowhere/read", status=404)["code"] == "not_found"


def test_a_folder_is_tried(tmp_path: Path) -> None:
    app = _open(tmp_path)
    assert _do(app, "POST", "/sources/closed/test") == {"schema": 1, "source": "closed", "ok": True}
    (tmp_path / "private place").rename(tmp_path / "elsewhere")
    assert _do(app, "POST", "/sources/closed/test")["problem"] == "unreadable"


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ([object()], {"ok": True, "lists": True}),
        ([], {"ok": True, "lists": False}),
        (UpstreamError("http://user:pass@shop.example.org said 502"), {"ok": False, "problem": "unreachable"}),
        (CertificateBlocked("no"), {"ok": False, "problem": "certificate"}),
        (Outdated("old"), {"ok": False, "problem": "outdated"}),
    ],
)
def test_a_shop_is_tried_and_only_a_word_says_what_is_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: Any, expected: dict[str, Any]
) -> None:
    class Shop:
        def listing(self) -> Any:
            if isinstance(said, Exception):
                raise said
            return iter(said)

        def close(self) -> None:
            pass

    app = _bridge(tmp_path, sources=[TinfoilSource("shop", "http://shop.example.org")], api=ApiPlan(enabled=True))
    monkeypatch.setattr(app.state.runtime, "open_shop", lambda *_: Shop())
    assert _do(app, "POST", "/sources/shop/test") == {"schema": 1, "source": "shop", **expected}


def test_hashing_a_source_again_asks_for_its_name(tmp_path: Path) -> None:
    app = _open(tmp_path)
    _do(app, "POST", "/sources/open/rehash", {"confirm": "closed"}, status=400)
    _do(app, "POST", "/sources/open/rehash", {}, status=400)
    assert app.state.runtime.index.counts()["pending"] == 0
    assert _do(app, "POST", "/sources/open/rehash", {"confirm": "open"}, status=202)["files"] == 3
    assert _do(app, "POST", "/sources/open/rehash", {"confirm": "open"}, status=202)["files"] == 0  # nothing left to do
    assert app.state.runtime.index.counts()["pending"] == 3
    assert _journal(app, "rehash") == [("open", "3 files", True)]


# -- the files -------------------------------------------------------------------------------------------


def test_files_are_hashed_again_each_line_with_its_result(tmp_path: Path) -> None:
    app = _open(tmp_path)
    update = _files(app)[UPDATE]["id"]
    asked = {"titles": [MOSS.lower(), "0100000000000000"], "files": [update, "f_nothing"], "dry_run": True}
    tried = _do(app, "POST", "/library/rehash", asked, status=202)
    assert [(line["result"], line["files"]) for line in tried["items"]] == [
        ("queued", 3),
        ("not_found", 0),
        ("queued", 1),
        ("not_found", 0),
    ]
    assert tried["files"] == 3 and tried["dry_run"]
    assert app.state.runtime.index.counts()["pending"] == 0 and _journal(app, "rehash") == []
    done = _do(app, "POST", "/library/rehash", asked | {"dry_run": False}, status=202)
    assert done["items"] == tried["items"] and app.state.runtime.index.counts()["pending"] == 3
    assert _journal(app, "rehash") == [(MOSS, "3 files", True)]
    assert _do(app, "GET", f"/library/titles/{MOSS}")["pending"] == 3  # seen at once


def test_a_request_gives_five_hundred_lines_at_most(tmp_path: Path) -> None:
    app = _open(tmp_path)
    _do(app, "POST", "/library/rehash", {"titles": ["a"] * writing.MOST}, status=202)
    _do(app, "POST", "/library/rehash", {"titles": ["a"] * writing.MOST, "files": ["b"]}, status=400)
    _do(app, "POST", "/library/rehash", {}, status=400)


def test_a_file_is_deleted_when_its_name_is_said_again(tmp_path: Path) -> None:
    app = _open(tmp_path)
    path = f"/library/files/{_files(app)[UPDATE]['id']}"
    _do(app, "DELETE", path, status=400)
    _do(app, "DELETE", path, status=400, params={"confirm": DLC})
    assert (tmp_path / "games" / UPDATE).exists()
    assert _do(app, "DELETE", path, params={"confirm": UPDATE})["title_id"] == MOSS
    assert not (tmp_path / "games" / UPDATE).exists() and list(_files(app)) == [FIRST, DLC]
    assert _journal(app, "deleted") == [(MOSS, "1 file", True)]
    _do(app, "DELETE", path, status=404, params={"confirm": UPDATE})
    assert len(_journal(app, "deleted")) == 1


def test_a_package_in_parts_is_deleted_whole(tmp_path: Path) -> None:
    app, whole = _open(tmp_path), "Slow Boat [0100EEEE00000000][v0].nsp"
    for n in range(3):
        (tmp_path / "games" / f"{whole}.0{n}").write_bytes(b"part")
    app.state.runtime.cycle(batch=50)
    app.state.runtime.browser.forget()
    file = _files(app, "0100EEEE00000000")[whole]
    _do(app, "DELETE", f"/library/files/{file['id']}", params={"confirm": whole})
    assert not list((tmp_path / "games").glob("Slow Boat*"))


def test_nothing_is_changed_in_a_closed_folder_nor_through_a_link(tmp_path: Path) -> None:
    app = _open(tmp_path)
    ((name, file),) = _files(app, TIDE).items()
    path = f"/library/files/{file['id']}"
    assert _do(app, "DELETE", path, status=403, params={"confirm": name})["code"] == "read_only"
    assert _do(app, "POST", f"{path}/convert", {}, status=403)["code"] == "read_only"
    link, outside = tmp_path / "games" / UPDATE, tmp_path / "outside.nsp"
    ident = _files(app)[UPDATE]["id"]
    link.rename(outside)
    link.symlink_to(outside)
    _do(app, "DELETE", f"/library/files/{ident}", status=404, params={"confirm": UPDATE})
    assert link.is_symlink() and outside.exists()


# -- converting ------------------------------------------------------------------------------------------


def _over(app: Any, ident: str) -> dict[str, Any]:
    for _ in range(200):
        found: dict[str, Any] = _do(app, "GET", f"/tasks/{ident}")
        if found["state"] not in ("queued", "running"):
            return found
        time.sleep(0.05)
    raise AssertionError(found)


@pytest.fixture
def ready(tmp_path: Path, tool: Path) -> Any:
    app = _open(tmp_path)
    (app.state.compressor.state_dir / "prod.keys").write_text("master_key_00 = 00\n")
    return app


def test_a_file_is_converted_and_the_task_followed(ready: Any, tmp_path: Path) -> None:
    path = f"/library/files/{_files(ready)[UPDATE]['id']}/convert"
    answer = _client(ready).post(BASE + path, headers=_bearer(ready, "library.convert"), json={"level": 10})
    task = answer.json()
    assert answer.status_code == 202 and answer.headers["location"] == f"{BASE}/tasks/{task['id']}"
    assert task["kind"] == "compress" and task["format"] == "nsz" and task["title_id"] == MOSS
    assert _over(ready, task["id"])["state"] == "done"
    assert (tmp_path / "games" / UPDATE).exists()
    assert _journal(ready, "converting") == _journal(ready, "converted") == [(MOSS, "nsp→nsz", True)]
    assert _do(ready, "POST", path, {}, status=409)["code"] == "conflict"  # the result is there: hours not spent again
    assert _do(ready, "POST", f"/tasks/{task['id']}/cancel", status=409)["code"] == "conflict"


def test_asking_twice_is_one_task_and_stopping_twice_one_stop(
    ready: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_NSZ", "slow")
    files = _files(ready)
    first = _do(ready, "POST", f"/library/files/{files[UPDATE]['id']}/convert", {}, status=202)
    path = f"/library/files/{files[DLC]['id']}/convert"
    second = _do(ready, "POST", path, {}, status=202)
    assert _do(ready, "POST", path, {}, status=202)["id"] == second["id"] != first["id"]
    assert _do(ready, "POST", path, {"level": 22}, status=409)["code"] == "conflict"
    assert _do(ready, "GET", "/tasks")["total"] == 2 and len(_journal(ready, "converting")) == 2
    for _ in range(2):
        assert _do(ready, "POST", f"/tasks/{second['id']}/cancel", status=202)["state"] == "cancelled"
        _do(ready, "POST", f"/tasks/{first['id']}/cancel", status=202)
    assert _over(ready, first["id"])["state"] == "cancelled"
    assert len(_journal(ready, "conversion_cancelled")) == 2
    assert not list((tmp_path / "games").glob("*.nsz"))


def test_the_original_goes_only_for_a_token_that_may_delete(ready: Any, tmp_path: Path) -> None:
    path, body = f"/library/files/{_files(ready)[UPDATE]['id']}/convert", {"delete_original": True}
    refused = _do(ready, "POST", path, body, "library.convert", status=403)
    assert "files.delete" in refused["detail"] and _do(ready, "GET", "/tasks")["total"] == 0
    task = _do(ready, "POST", path, body, "library.convert", "files.delete", status=202)
    assert _over(ready, task["id"])["state"] == "done" and not (tmp_path / "games" / UPDATE).exists()


def test_without_the_keys_nothing_is_converted(tmp_path: Path, tool: Path) -> None:
    app = _open(tmp_path)
    refused = _do(app, "POST", f"/library/files/{_files(app)[UPDATE]['id']}/convert", {}, status=409)
    assert refused["code"] == "not_ready" and "prod.keys" in refused["detail"]


def test_a_conversion_that_waits_is_never_forgotten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Compressor, "_work", lambda _: None)  # nothing starts
    compressor = Compressor(tmp_path)
    ids = [compressor.ask("s", f"{n}.nsp", MOSS)[0].id for n in range(KEEP)]  # type: ignore[union-attr]
    with pytest.raises(QueueFull):
        compressor.ask("s", "more.nsp", MOSS)
    compressor.cancel(ids[7])
    last = compressor.ask("s", "more.nsp", MOSS)[0]
    assert last is not None and {j.id for j in compressor.jobs()} == {*ids, last.id} - {ids[7]}
    assert len(compressor.jobs()) == KEEP


# -- the game of an ignored file ----------------------------------------------------------------------------


def test_an_ignored_file_is_given_a_game_and_the_game_forgotten(tmp_path: Path) -> None:
    app = _open(tmp_path)
    (ignored,) = _do(app, "GET", "/library/ignored")["items"]
    assert ignored["assignable"]
    path, body = f"/library/files/{ignored['id']}/game", {"kind": "base", "game": TIDE, "size": ignored["size"]}
    assert _do(app, "PUT", path, body | {"size": 999}, status=409)["code"] == "conflict"
    assert "version" in _do(app, "PUT", path, body | {"kind": "update"}, status=400)["detail"]
    for _ in range(2):
        chosen = _do(app, "PUT", path, body)
        assert chosen["title_id"] == TIDE and chosen["type"] == "base"
    assert len(_journal(app, "associated")) == 1 and _journal(app, "associated")[0][2]
    app.state.runtime.cycle(batch=50)
    app.state.runtime.browser.forget()
    held = _files(app, TIDE)["mystery.nsp"]
    assert held["by_hand"] and held["id"] == ignored["id"]  # the same id, before and after
    assert _do(app, "PUT", path, body | {"game": MOSS})["title_id"] == MOSS  # changed
    _do(app, "DELETE", path)
    _do(app, "DELETE", path, status=404)
    assert len(_journal(app, "association_removed")) == 1


def test_a_file_that_says_its_game_is_not_given_another(tmp_path: Path) -> None:
    app = _open(tmp_path)
    file = _files(app)[UPDATE]
    _do(app, "PUT", f"/library/files/{file['id']}/game", {"kind": "base", "game": TIDE, "size": 6}, status=404)


# -- the homebrew ----------------------------------------------------------------------------------------------


@pytest.fixture
def settled(tmp_path: Path) -> Any:
    """A bridge whose settings are in a file."""
    app = _open(tmp_path)
    save(app.state.admin_pages.config_path, app.state.runtime.config)
    return app


def test_a_repository_is_followed_then_no_longer(settled: Any) -> None:
    file, body = settled.state.admin_pages.config_path, {"asset": "*.nro", "kind": "tool"}
    for _ in range(2):
        assert _do(settled, "PUT", REPO, body) == {
            "schema": 1,
            "repository": "example/tool",
            "asset": "*.nro",
            "kind": "tool",
            "prerelease": False,
            "served": False,
            "archived": False,
            "risks": [],
            "held": False,
        }
    assert load(file).homebrew == [HomebrewRepo("example/tool", "*.nro", "tool")]
    assert settled.state.runtime.config.homebrew == load(file).homebrew  # in effect at once
    assert _do(settled, "PUT", REPO.replace("example", "Example"), {}, status=409)["code"] == "conflict"
    assert [r["repository"] for r in _do(settled, "GET", REPO.rpartition("/example")[0])["items"]] == ["example/tool"]
    ((subject, detail, by_token),) = _journal(settled, "settings")
    assert subject.startswith("API: Script") and "homebrew" in detail and by_token
    assert _do(settled, "DELETE", REPO)["repository"] == "example/tool"
    _do(settled, "DELETE", REPO, status=404)
    assert load(file).homebrew == [] and len(_journal(settled, "settings")) == 2


def test_a_repository_that_makes_no_sense_is_refused(settled: Any) -> None:
    _do(settled, "PUT", "/library/homebrew/repositories/-bad/tool", {}, status=400)
    _do(settled, "PUT", REPO, {"kind": "virus"}, status=400)
    assert load(settled.state.admin_pages.config_path).homebrew == []


def test_the_releases_are_asked_for_again_once(settled: Any) -> None:
    _do(settled, "PUT", REPO, {})
    watch = settled.state.runtime.releases
    for _ in range(2):
        _do(settled, "POST", "/library/homebrew/check", status=202)
    assert watch._wake.is_set() and _journal(settled, "read_again") == [("homebrew", "", True)]
    row = settled.state.runtime.releases.watches
    assert row == {} or all(w.next == 0 for w in row.values())
