# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of the GitHub repositories served as homebrew: add by link, remove, read again, settings kept."""

from __future__ import annotations

from pathlib import Path

from lantern_bridge.config import HomebrewRepo, load, parse_text
from test_admin import _admin, _client, _csrf
from test_observer import _with_observer


def _add(client, csrf: str, repo: str, **extra: str):  # type: ignore[no-untyped-def]
    return client.post("/admin/homebrew/add", data={"csrf": csrf, "back": "homebrew", "repo": repo, **extra})


def test_a_repository_is_added_by_its_link_and_kept_in_the_settings(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    page = client.get("/admin/homebrew")
    assert page.status_code == 200 and "No repository yet" in page.text
    csrf = _csrf(page.text)
    reply = _add(client, csrf, "https://github.com/someone/tool", asset="*.nro", kind="tool", prerelease="on")
    assert reply.status_code == 303 and reply.headers["location"] == "/admin/homebrew?m=homebrew_added"
    saved = load(tmp_path / "state" / "config.toml").homebrew
    assert saved == [HomebrewRepo("someone/tool", "*.nro", "tool", True)]
    listed = client.get("/admin/homebrew").text
    assert "someone/tool" in listed and "https://github.com/someone/tool" in listed


def test_a_bad_or_double_repository_is_refused_on_the_same_page(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    csrf = _csrf(client.get("/admin/homebrew").text)
    bad = _add(client, csrf, "https://gitlab.com/a/b")
    assert (
        bad.status_code == 400
        and "Only a repository of github.com can be added." in bad.text
        and "Add a repository" in bad.text
    )
    assert _add(client, csrf, "someone/tool").status_code == 303
    twice = _add(client, csrf, "Someone/Tool")
    assert twice.status_code == 400 and "That repository is already there." in twice.text
    assert _add(client, csrf, "a/b", kind="spaceship").status_code == 400


def test_a_repository_is_removed_and_read_again_on_demand(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    csrf = _csrf(client.get("/admin/homebrew").text)
    _add(client, csrf, "someone/tool")
    again = client.post("/admin/homebrew/check", data={"csrf": csrf, "repo": "someone/tool"})
    assert again.status_code == 303 and again.headers["location"].endswith("?m=homebrew_checking")
    gone = client.post("/admin/homebrew/remove", data={"csrf": csrf, "back": "homebrew", "repo": "someone/tool"})
    assert gone.status_code == 303 and load(tmp_path / "state" / "config.toml").homebrew == []
    missing = client.post("/admin/homebrew/remove", data={"csrf": csrf, "back": "homebrew", "repo": "someone/tool"})
    assert missing.status_code == 400 and "That repository is not there." in missing.text


def test_the_journal_says_the_repository_changed_without_a_value(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    _add(client, _csrf(client.get("/admin/homebrew").text), "someone/tool")
    journal = client.get("/admin/activity?kind=bridge").text
    assert "homebrew" in journal


def test_the_observer_cannot_open_the_page_or_change_it(tmp_path: Path) -> None:
    boss, eye = _with_observer(tmp_path)
    assert eye.get("/admin/homebrew").status_code == 403
    assert eye.post("/admin/homebrew/add", data={"csrf": "x", "repo": "a/b"}).status_code == 403
    assert "/admin/homebrew" not in eye.get("/admin/").text
    assert boss.get("/admin/homebrew").status_code == 200


def test_the_settings_file_keeps_the_repositories_and_refuses_nonsense() -> None:
    head = 'uid = "6df832d0-7d7a-4b5e-9f2a-d8f775ed93f1"\nschema = 1\n'
    config = parse_text(head + 'github_token_env = "GH"\n[[homebrew]]\nrepo = "a/b"\nkind = "tool"\n')
    assert config.homebrew == [HomebrewRepo("a/b", None, "tool", False)] and config.github_token_env == "GH"
    again = parse_text(config.to_toml())
    assert again.homebrew == config.homebrew
    for bad in (
        '[[homebrew]]\nrepo = "https://gitlab.com/a/b"\n',
        '[[homebrew]]\nrepo = "a/b"\nkind = "boat"\n',
        '[[homebrew]]\nrepo = "a/b"\n[[homebrew]]\nrepo = "A/B"\n',
        '[[homebrew]]\nrepo = "a/b"\nprerelease = "yes"\n',
        'github_token_env = ""\n',
        "homebrew = 3\n",
    ):
        try:
            parse_text(head + bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_a_restart_serves_what_was_kept_without_reading_github(tmp_path: Path) -> None:
    from lantern.server.library import MemoryLibrary

    from lantern_bridge.runtime import Runtime
    from test_releases import Fake, _releases

    state = tmp_path / "state"
    repo = HomebrewRepo("someone/tool")
    _releases(state, Fake()).check(repo)
    config = parse_text(
        f'uid = "6df832d0-7d7a-4b5e-9f2a-d8f775ed93f1"\nschema = 1\n[[homebrew]]\nrepo = "{repo.repo}"\n'
    )
    library = MemoryLibrary()
    runtime = Runtime(config, state, library)
    try:
        assert [e.id for e in library.homebrew([])] == ["com.github.someone.tool"]
        assert runtime.releases is not None and runtime.releases.status()[0]["served"] is True
    finally:
        runtime.stop()


def test_a_held_repository_is_shown_and_accepted_from_its_line(tmp_path: Path) -> None:
    from lantern_bridge.releases import HELD_REPOSITORY
    from test_releases import Fake, _releases

    client = _admin(_client(tmp_path, sources=True))
    csrf = _csrf(client.get("/admin/homebrew").text)
    _add(client, csrf, "someone/tool")
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    fake = Fake()
    runtime.releases = _releases(tmp_path / "read", fake)
    repo = HomebrewRepo("someone/tool")
    runtime.releases.check(repo)
    fake.about.update(id=101, archived=True, full_name="someone/new-tool")
    watch = runtime.releases.check(repo)
    page = client.get("/admin/homebrew").text
    for shown in (HELD_REPOSITORY, "archived on GitHub", "GitHub now calls it someone/new-tool.", "/homebrew/accept"):
        assert shown in page
    stale = client.post("/admin/homebrew/accept", data={"csrf": csrf, "repo": "someone/tool", "pending": "id:a.b"})
    assert stale.status_code == 409 and "That changed" in stale.text
    reply = client.post("/admin/homebrew/accept", data={"csrf": csrf, "repo": "someone/tool", "pending": watch.pending})
    assert reply.status_code == 303 and runtime.releases.check(repo).error == ""


def test_a_repository_goes_back_from_its_line_and_is_followed_again(tmp_path: Path) -> None:
    from test_releases import Fake, _releases

    client = _admin(_client(tmp_path, sources=True))
    csrf = _csrf(client.get("/admin/homebrew").text)
    _add(client, csrf, "someone/tool")
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    fake = Fake()
    runtime.releases = _releases(tmp_path / "read", fake)
    repo = HomebrewRepo("someone/tool")
    runtime.releases.check(repo)
    fake.tag, fake.etag, fake.assets = "v1.1.0", '"two"', {"tool.nro": b"NRO0 newer"}
    sha256 = runtime.releases.check(repo).previous["sha256"]
    page = client.get("/admin/homebrew").text
    assert "Go back to v1.0.0" in page and "The version before is kept: v1.0.0." in page
    done = client.post("/admin/homebrew/back", data={"csrf": csrf, "repo": repo.repo, "version": sha256})
    assert done.headers["location"].endswith("?m=homebrew_back")
    page = client.get("/admin/homebrew").text
    assert "Held on v1.0.0" in page and "Follow new versions again" in page
    done = client.post("/admin/homebrew/follow", data={"csrf": csrf, "repo": repo.repo})
    assert done.headers["location"].endswith("?m=homebrew_follow")
    assert runtime.releases.watches[repo.repo].tag == "v1.1.0"


def test_a_repository_can_ask_before_an_update_and_is_approved_from_its_line(tmp_path: Path) -> None:
    from test_releases import Fake, _releases

    client = _admin(_client(tmp_path, sources=True))
    csrf = _csrf(client.get("/admin/homebrew").text)
    _add(client, csrf, "someone/tool")
    on = {"csrf": csrf, "back": "homebrew", "repo": "someone/tool", "on": "1"}
    assert client.post("/admin/homebrew/ask", data=on).headers["location"] == "/admin/homebrew?m=homebrew_asks_set"
    saved = load(tmp_path / "state" / "config.toml").homebrew
    assert saved == [HomebrewRepo("someone/tool", approve=True)]
    assert client.post("/admin/homebrew/ask", data={**on, "repo": "a/b"}).status_code == 400

    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    fake = Fake()
    runtime.releases = _releases(tmp_path / "read", fake, saved[0])
    runtime.releases.check(saved[0])
    fake.tag, fake.etag, fake.assets = "v1.1.0", '"two"', {"tool.nro": b"NRO0 newer"}
    sha256 = runtime.releases.check(saved[0]).waiting["sha256"]
    page = client.get("/admin/homebrew").text
    assert "Waiting for your approval" in page and "Approve 1.1.0" in page and ">Update by itself</button>" in page
    stale = client.post("/admin/homebrew/approve", data={"csrf": csrf, "repo": "someone/tool", "version": "x"})
    assert stale.status_code == 409
    done = client.post("/admin/homebrew/approve", data={"csrf": csrf, "repo": "someone/tool", "version": sha256})
    assert done.headers["location"].endswith("?m=homebrew_approve")
    assert runtime.releases.watches["someone/tool"].tag == "v1.1.0"


def test_the_settings_file_keeps_who_asks_before_an_update() -> None:
    head = 'uid = "6df832d0-7d7a-4b5e-9f2a-d8f775ed93f1"\nschema = 1\n'
    config = parse_text(head + '[[homebrew]]\nrepo = "a/b"\napprove = true\n')
    assert config.homebrew[0].approve and "approve = true" in config.to_toml()
