# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The homebrew of a source: read without offering anything, then served as chosen from one download, and withdrawn
when a grave risk appears."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from lantern.models import Homebrew

from homebrew_host import HOUSE, PNG, SOURCE, Clock, Host, nro, only, packed, served
from lantern_bridge.config import BIVOUAC, Config, ConfigError, HomebrewSource, parse_text
from lantern_bridge.homebrew_packages import Unservable, pack
from lantern_bridge.homebrew_sources import COMING, FAILED, FOLLOWED, HELD, NONE, OFFERED, Choices, token
from lantern_bridge.open_source import File as Released
from lantern_bridge.open_source import Install, SourceError, folder_name

KEY = folder_name(SOURCE)
UID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
BRICK = {"kind": "brick", "what": "Writes to the internal memory", "protect": "Make a backup first"}
CRASH = {"kind": "crash", "what": "May freeze a game that is loading"}


def _host(*idents: str, **fields: Any) -> Host:
    host = Host()
    for ident in idents or ("paper-lamp", "tide-clock"):
        host.app(ident, **fields)
    host.publish()
    return host


def _entries(library: Any) -> dict[str, Homebrew]:
    return {entry.id: entry for entry in library.homebrew(())}


def _data(library: Any, entry: Homebrew) -> bytes:
    file = library._files[entry.package.file.rsplit("/", 1)[-1]]
    return Path(file.path).read_bytes()


def _states(service: Any) -> dict[str, str]:
    return {app.row.id: app.state for app in service.apps(only(service))}


# -- reading --


def test_a_source_is_read_and_nothing_of_it_is_offered(tmp_path: Path) -> None:
    host = _host()
    service, library = served(tmp_path, host)
    service.pass_()
    assert not _entries(library) and _states(service) == {"paper-lamp": NONE, "tide-clock": NONE}
    assert not any("files.example.org" in one or "/app/" in one for one in host.asked)


def test_a_day_without_news_costs_one_conditional_read(tmp_path: Path) -> None:
    host, clock = _host(), Clock()
    service, _ = served(tmp_path, host, clock=clock)
    service.pass_()
    host.asked.clear()
    clock.now += 23 * 3600
    service.pass_()
    assert not host.asked
    clock.now += 2 * 3600
    service.pass_()
    assert dict(host.asked) == {SOURCE: 1}


def test_a_source_that_does_not_answer_changes_nothing_here(tmp_path: Path) -> None:
    host, clock = _host(), Clock()
    service, library = served(tmp_path, host, clock=clock)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    host.answer = lambda request, address: httpx.Response(503)
    clock.now += 25 * 3600
    service.pass_()
    assert service.readings[KEY].error == "The source answered 503." and len(_entries(library)) == 1
    assert [error for _, error in service.failing()] == ["The source answered 503."]
    # and after a restart, without a word on the network
    host.asked.clear()
    again, other = served(tmp_path, host, clock=clock)
    assert list(_entries(other)) == ["org.example.homebrew.paper-lamp"] and not host.asked
    assert _states(again)["paper-lamp"] == OFFERED


def test_a_newer_schema_is_absent_and_the_copy_kept(tmp_path: Path) -> None:
    host, clock = _host(), Clock()
    service, _ = served(tmp_path, host, clock=clock)
    service.pass_()
    before = (only(service).folder / "source.json").read_bytes()
    host.more = {"schema": 2}
    host.publish()
    clock.now += 25 * 3600
    service.pass_()
    assert "newer version" in service.readings[KEY].error and len(_states(service)) == 2
    assert (only(service).folder / "source.json").read_bytes() == before


def test_a_list_that_is_not_the_one_announced_is_not_taken(tmp_path: Path) -> None:
    host = _host()
    host.pages[f"{host.base}apps-switch.json"] += b" "
    service, _ = served(tmp_path, host)
    service.pass_()
    assert "changed while it was read" in service.readings[KEY].error and not _states(service)


def test_a_state_of_a_newer_schema_is_read_as_absent_and_never_written_over(tmp_path: Path) -> None:
    path = tmp_path / "homebrew" / "sources" / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"schema": 9, "sources": {"later": 1}}', encoding="utf-8")
    service, _ = served(tmp_path, _host())
    service.pass_()
    assert json.loads(path.read_text(encoding="utf-8")) == {"schema": 9, "sources": {"later": 1}}


@pytest.mark.parametrize(
    "wrong", ["[]", "{", '{"schema": 1}', '{"schema": 1, "sources": {"KEY": {"apps": {"a": 3}, "reading": []}}}']
)
def test_a_damaged_state_is_no_obstacle(tmp_path: Path, wrong: str) -> None:
    path = tmp_path / "homebrew" / "sources" / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text(wrong.replace("KEY", KEY), encoding="utf-8")
    service, _ = served(tmp_path, _host())
    service.pass_()
    assert len(_states(service)) == 2


def test_what_this_version_does_not_know_in_the_state_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "homebrew" / "sources" / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"schema": 1, "sources": {}, "later": 7}', encoding="utf-8")
    service, _ = served(tmp_path, _host())
    service.pass_()
    assert json.loads(path.read_text(encoding="utf-8"))["later"] == 7


# -- serving --


def test_a_chosen_homebrew_is_taken_once_and_served(tmp_path: Path) -> None:
    host = _host()
    host.app(
        "paper-lamp",
        owner={"login": "someone"},
        repository={"url": "https://github.com/someone/lamp", "license": "MIT"},
    )
    host.publish()
    service, library = served(tmp_path, host)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    assert _states(service)["paper-lamp"] == COMING
    service.pass_()
    entry = _entries(library)["org.example.homebrew.paper-lamp"]
    assert (entry.name, entry.author, entry.license, entry.version) == ("Paper Lamp", "someone", "MIT", "1.0")
    assert entry.package.path == f"/switch/{entry.id}/{entry.id}.nro" and _data(library, entry) == nro("paper-lamp")
    assert "Example source" in (entry.description or "")
    position = library.position()
    service.wake()
    service.pass_()
    assert library.position() == position  # nothing moved: the consoles are told nothing
    assert sum(n for address, n in host.asked.items() if "files.example.org" in address) == 1


def test_a_new_version_replaces_the_old_one_whose_file_leaves(tmp_path: Path) -> None:
    host, clock = _host("paper-lamp"), Clock()
    service, library = served(tmp_path, host, clock=clock)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    old = _entries(library)["org.example.homebrew.paper-lamp"]
    host.app("paper-lamp", nro("brighter"), version="0.9", date="2026-11-01")  # authors write versions as they like
    host.publish()
    clock.now += 25 * 3600
    service.pass_()
    new = _entries(library)["org.example.homebrew.paper-lamp"]
    assert new.version == "0.9" and new.build > old.build and _data(library, new) == nro("brighter")
    files = {one.name for one in (tmp_path / "homebrew" / "sources" / "files").iterdir()}
    assert files == {hashlib.sha256(one).hexdigest() for one in (nro("paper-lamp"), nro("brighter"))}
    host.app("paper-lamp", nro("softer"), version="1.1", date="2026-12-20")
    host.publish()
    clock.now += 25 * 3600
    service.pass_()
    files = {one.name for one in (tmp_path / "homebrew" / "sources" / "files").iterdir()}
    assert files == {hashlib.sha256(one).hexdigest() for one in (nro("brighter"), nro("softer"))}  # only one before


# -- going back --

PAPER = "org.example.homebrew.paper-lamp"


def _two_versions(tmp_path: Path, **more: Any) -> tuple[Host, Clock, Any, Any]:
    host, clock = _host("paper-lamp"), Clock()
    service, library = served(tmp_path, host, clock=clock, **more)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    _release(host, clock, service, "2.0", "brighter")
    return host, clock, service, library


def _release(host: Host, clock: Clock, service: Any, version: str, name: str, **fields: Any) -> None:
    host.app("paper-lamp", nro(name), version=version, date="2026-12-20", **fields)
    host.publish()
    clock.now += 25 * 3600
    service.pass_()


def _kept(service: Any) -> str:
    return token(service.served[KEY]["paper-lamp"].previous.get("packages", []))


def test_going_back_serves_the_version_before_with_a_later_build_and_holds_it_there(tmp_path: Path) -> None:
    host, clock, service, library = _two_versions(tmp_path)
    newest = _entries(library)[PAPER]
    assert not service.go_back(KEY, "paper-lamp", "sha256")  # not what was shown
    assert service.go_back(KEY, "paper-lamp", _kept(service))
    old = _entries(library)[PAPER]
    assert old.version == "1.0" and old.build > newest.build and _data(library, old) == nro("paper-lamp")
    assert not service.go_back(KEY, "paper-lamp", _kept(service))
    _release(host, clock, service, "3.0", "softer")
    assert _entries(library)[PAPER].version == "1.0"
    service, library = served(tmp_path, host, clock=clock)  # a restart does not forget
    assert _entries(library)[PAPER].build == old.build
    assert service.follow(KEY, "paper-lamp") and not service.follow(KEY, "paper-lamp")
    again = _entries(library)[PAPER]
    assert again.version == "2.0" and again.build > old.build and _data(library, again) == nro("brighter")
    clock.now += 25 * 3600
    service.pass_()
    latest = _entries(library)[PAPER]
    assert latest.version == "3.0" and latest.build > again.build


@pytest.mark.parametrize("risk_stays", [True, False])
def test_a_version_a_grave_risk_took_off_is_never_gone_back_to(tmp_path: Path, risk_stays: bool) -> None:
    host, clock = _host("paper-lamp"), Clock()
    service, library = served(tmp_path, host, clock=clock)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    _release(host, clock, service, "1.0", "paper-lamp", risks=[BRICK])
    assert not _entries(library)
    _release(host, clock, service, "2.0", "brighter", risks=[BRICK] if risk_stays else [])
    if risk_stays:
        service.choose(KEY, "paper-lamp")  # accepted: the new version is offered
        service.pass_()
    assert _entries(library)[PAPER].version == "2.0" and _kept(service) == ""


def test_a_version_held_onto_that_a_risk_takes_off_does_not_come_back_by_itself(tmp_path: Path) -> None:
    host, clock, service, library = _two_versions(tmp_path)
    assert service.go_back(KEY, "paper-lamp", _kept(service))
    _release(host, clock, service, "2.0", "brighter", risks=[BRICK])
    assert not _entries(library) and _states(service)["paper-lamp"] == HELD
    _release(host, clock, service, "2.0", "brighter", risks=[])
    assert not _entries(library) and _states(service)["paper-lamp"] == HELD
    service.choose(KEY, "paper-lamp")  # offered again: the latest, not the one taken off
    assert _entries(library)[PAPER].version == "2.0" and _kept(service) == ""


def test_another_file_than_the_one_described_is_never_served(tmp_path: Path) -> None:
    host, clock = _host("paper-lamp"), Clock()
    address = next(one for one in host.pages if "files.example.org" in one)
    good, host.pages[address] = host.pages[address], b"something else"
    service, library = served(tmp_path, host, clock=clock)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    app = service.apps(only(service))[0]
    assert app.state == FAILED and "not the one the source describes" in app.why and not _entries(library)
    assert not list((tmp_path / "homebrew" / "sources" / "files").iterdir())
    service.pass_()
    assert host.asked[address] == 1  # not asked again at once
    host.pages[address] = good
    clock.now += 2 * 3600
    service.pass_()
    assert _states(service)["paper-lamp"] == OFFERED


def test_one_left_out_goes_at_once_and_its_file_with_it(tmp_path: Path) -> None:
    service, library = served(tmp_path, _host("paper-lamp"))
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    address = _entries(library)["org.example.homebrew.paper-lamp"].package.file
    service.leave_out(KEY, "paper-lamp")
    assert not _entries(library) and address.rsplit("/", 1)[-1] not in library._files
    service.pass_()
    assert not list((tmp_path / "homebrew" / "sources" / "files").iterdir())


def test_one_that_leaves_its_source_leaves_the_offer(tmp_path: Path) -> None:
    host, clock = _host(), Clock()
    service, library = served(tmp_path, host, clock=clock)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    del host.sheets["paper-lamp"]
    host.publish()
    clock.now += 25 * 3600
    service.pass_()
    assert not _entries(library)
    with pytest.raises(SourceError):
        service.choose(KEY, "paper-lamp")


def test_a_build_for_each_console_makes_one_homebrew(tmp_path: Path) -> None:
    host = Host()
    first = host.app("paper-lamp")
    host.app("paper-lamp", nro("lamp", "switch2"), console="switch2", files=first["files"], file_name="lamp2.nro")
    host.publish()
    service, library = served(tmp_path, host)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    [entry] = _entries(library).values()
    assert entry.package.consoles == ["switch1"]
    assert [one.consoles for one in entry.console_packages or []] == [["switch2"]]
    assert service.apps(only(service))[0].consoles == ("switch1", "switch2")


def _both(host: Host, ident: str, data: bytes, **fields: Any) -> None:
    """Lists one and the same file for the two consoles."""
    first = host.app(ident, data)
    host.app(ident, data, console="switch2", files=first["files"], **fields)


def _offered(tmp_path: Path, host: Host, *configs: HomebrewSource) -> Homebrew:
    host.publish()
    service, library = served(tmp_path, host, *configs)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    [entry] = _entries(library).values()
    return entry


def test_a_silent_program_is_for_the_console_its_source_lists_it_for(tmp_path: Path) -> None:
    entry = _offered(tmp_path, _host("paper-lamp"))
    assert entry.package.consoles == ["switch1"] and not entry.console_packages


@pytest.mark.parametrize("read", [(), ("switch",), ("switch2",)])
def test_one_file_listed_for_both_says_both_whatever_the_settings_read(tmp_path: Path, read: tuple[str, ...]) -> None:
    host = Host()
    _both(host, "paper-lamp", nro("lamp"))
    entry = _offered(tmp_path, host, HomebrewSource(SOURCE, consoles=read))
    assert entry.package.consoles == ["switch1", "switch2"] and not entry.console_packages


def test_what_a_program_states_holds_over_what_its_source_lists(tmp_path: Path) -> None:
    host = Host()
    host.app("paper-lamp", nro("lamp", "switch2"))
    assert _offered(tmp_path, host).package.consoles == ["switch2"]


@pytest.mark.parametrize(("second", "expected"), [("", ["switch1"]), ("switch2", None)])
def test_an_archive_whose_programs_disagree_says_no_console(
    tmp_path: Path, second: str, expected: list[str] | None
) -> None:
    folder = "switch/org.example.homebrew.paper-lamp/"
    files = {folder + "lamp.nro": nro("lamp"), folder + "tool.nro": nro("tool", second)}
    host = Host()
    host.app("paper-lamp", packed(files), install={"how": "archive"}, file_name="lamp.zip")
    assert _offered(tmp_path, host).package.consoles == expected


def test_one_file_installed_in_two_ways_says_no_console(tmp_path: Path) -> None:
    host = Host()
    _both(host, "paper-lamp", nro("lamp"), install={"how": "file", "to": "switch/two/paper-lamp.nro"})
    assert _offered(tmp_path, host).package.consoles is None


def test_packages_made_before_the_consoles_were_said_are_made_again(tmp_path: Path) -> None:
    host, clock = _host("paper-lamp"), Clock()
    service, library = served(tmp_path, host, clock=clock)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    build = _entries(library)["org.example.homebrew.paper-lamp"].build
    path = tmp_path / "homebrew" / "sources" / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    for app in state["sources"][KEY]["apps"].values():
        del app["listed"]
        for one in app["packages"]:
            del one["package"]["consoles"]
    path.write_text(json.dumps(state), encoding="utf-8")
    host.asked.clear()

    again, other = served(tmp_path, host, clock=clock)
    assert _entries(other)["org.example.homebrew.paper-lamp"].package.consoles is None
    again.pass_()
    entry = _entries(other)["org.example.homebrew.paper-lamp"]
    assert entry.package.consoles == ["switch1"] and entry.build == build
    assert not host.asked  # from the copies here


def test_only_the_consoles_of_the_settings_are_read(tmp_path: Path) -> None:
    host = Host()
    host.app("paper-lamp")
    host.app("big-lamp", console="switch2")
    host.publish()
    service, _ = served(tmp_path, host, HomebrewSource(SOURCE, consoles=("switch2",)))
    service.pass_()
    assert list(_states(service)) == ["big-lamp"]


def test_the_repository_followed_on_github_wins(tmp_path: Path) -> None:
    host = _host("paper-lamp", repository={"url": "https://github.com/Someone/Lamp"})
    service, library = served(tmp_path, host, followed=lambda: ["someone/lamp"])
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    assert not _entries(library) and _states(service)["paper-lamp"] == FOLLOWED


def test_two_sources_that_call_themselves_alike_never_update_each_other(tmp_path: Path) -> None:
    first, second = _host("paper-lamp"), Host("https://other.example.net/source.json")
    second.app("paper-lamp", nro("other"))
    second.publish()
    first.pages |= {k: v for k, v in second.pages.items() if "files.example.org" not in k}
    service, library = served(tmp_path, first, HomebrewSource(SOURCE), HomebrewSource(second.url))
    service.pass_()
    for key in service.shelves:
        service.choose(key, "paper-lamp")
    service.pass_()
    names = sorted(_entries(library))
    assert len(names) in (1, 2) and "org.example.homebrew.paper-lamp" in names
    assert all(one.startswith(("org.example.homebrew.", f"local.s{folder_name(second.url)[:8]}.")) for one in names)
    one = service.shelves[folder_name(second.url)]
    assert service.identity(one, "paper-lamp").startswith("local.s")


def test_nobody_passes_for_bivouac(tmp_path: Path) -> None:
    host = Host(ident="dev.boreale.bivouac")
    host.app("paper-lamp")
    host.publish()
    service, _ = served(tmp_path, host)
    service.pass_()
    assert service.identity(only(service), "paper-lamp").startswith("local.s")


# -- the risks --


def test_a_risk_is_said_first_on_the_consoles(tmp_path: Path) -> None:
    host = _host("paper-lamp", risks=[CRASH, BRICK])
    service, library = served(tmp_path, host)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    [entry] = _entries(library).values()
    assert (entry.summary or "").startswith("Can brick the console. ")
    said = entry.description or ""
    assert said.startswith(
        "KNOWN RISKS\n- Can brick the console. Writes to the internal memory — Make a backup first\n- Can crash."
    )
    host.app("tide-clock")
    del host.sheets["tide-clock"]["risks"]
    host.publish()
    service.recheck()
    service.pass_()
    service.choose(KEY, "tide-clock")
    service.pass_()
    assert (_entries(library)["org.example.homebrew.tide-clock"].description or "").startswith("Nobody has looked")


def test_a_grave_risk_that_appears_withdraws_it_until_somebody_puts_it_back(tmp_path: Path) -> None:
    host, told = _host("paper-lamp", risks=[CRASH]), []
    service, library = served(tmp_path, host, event=lambda *said, **more: told.append(said))
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    assert len(_entries(library)) == 1
    host.app("paper-lamp", risks=[CRASH, BRICK])
    host.publish()
    service.recheck()
    service.pass_()
    assert not _entries(library) and [app.row.id for _, app in service.held()] == ["paper-lamp"]
    assert service.held()[0][1].held == ("brick",) and _states(service)["paper-lamp"] == HELD
    assert told == [("homebrew_held", "org.example.homebrew.paper-lamp", "brick")]
    # still so after a restart, and said once
    service, library = served(tmp_path, host, event=lambda *said, **more: told.append(said))
    service.pass_()
    assert not _entries(library) and len(told) == 1 and len(service.held()) == 1
    service.choose(KEY, "paper-lamp")
    service.pass_()
    assert len(_entries(library)) == 1 and not service.held()


def test_all_of_a_source_is_what_passes_its_level_without_a_known_risk(tmp_path: Path) -> None:
    host = Host()
    host.app("good-lamp", level="ridge")
    host.app("poor-lamp", level="valley")
    host.app("bare-lamp")
    host.app("wild-lamp", level="summit", risks=[CRASH])
    host.app("gone-lamp", level="summit")
    host.app("odd-lamp", level="summit", install=None)
    host.publish()
    service, library = served(tmp_path, host, HomebrewSource(SOURCE, mode="all"))
    service.pass_()
    service.leave_out(KEY, "gone-lamp")
    service.pass_()
    assert list(_entries(library)) == ["org.example.homebrew.good-lamp"]
    service, library = served(tmp_path, host, HomebrewSource(SOURCE, mode="all", level="", risky=True))
    service.pass_()
    assert sorted(one.rsplit(".", 1)[-1] for one in _entries(library)) == [
        "bare-lamp",
        "good-lamp",
        "poor-lamp",
        "wild-lamp",
    ]


def test_all_of_a_source_withdraws_what_turns_grave_and_drops_what_only_crashes(tmp_path: Path) -> None:
    host = _host(level="summit")
    service, library = served(tmp_path, host, HomebrewSource(SOURCE, mode="all"))
    service.pass_()
    assert len(_entries(library)) == 2
    host.app("paper-lamp", level="summit", risks=[BRICK])
    host.app("tide-clock", level="summit", risks=[CRASH])
    host.publish()
    service.recheck()
    service.pass_()
    assert not _entries(library) and [app.row.id for _, app in service.held()] == ["paper-lamp"]


# -- the choices --


def test_the_choices_of_a_newer_version_are_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "homebrew-choices.json"
    path.write_text('{"schema": 2, "sources": {}}', encoding="utf-8")
    choices = Choices(path)
    assert choices.chosen(SOURCE) == {} and choices.locked
    with pytest.raises(OSError, match="cannot be used"):
        choices.set(SOURCE, "paper-lamp", ())
    assert path.read_text(encoding="utf-8") == '{"schema": 2, "sources": {}}'


def test_the_choices_keep_what_they_do_not_know_and_follow_a_source_that_moves(tmp_path: Path) -> None:
    path = tmp_path / "homebrew-choices.json"
    chosen = {"paper-lamp": {"since": "2026-12-01T00:00:00Z", "risks": ["brick"], "why": "mine"}}
    path.write_text(
        json.dumps({"schema": 1, "sources": {SOURCE: {"chosen": chosen, "x": 1}}, "y": 2}), encoding="utf-8"
    )
    choices = Choices(path)
    assert choices.chosen(SOURCE) == {"paper-lamp": frozenset({"brick"})}
    choices.set(SOURCE, "paper-lamp", ["security"])
    choices.set(SOURCE, "tide-clock", None)
    choices.move(SOURCE, "https://new.example.org/source.json")
    said = json.loads(path.read_text(encoding="utf-8"))
    kept = said["sources"]["https://new.example.org/source.json"]
    assert said["y"] == 2 and kept["x"] == 1 and kept["refused"] == ["tide-clock"]
    assert kept["chosen"]["paper-lamp"] == {"since": "2026-12-01T00:00:00Z", "risks": ["security"], "why": "mine"}
    choices.move("https://new.example.org/source.json", None)
    assert json.loads(path.read_text(encoding="utf-8"))["sources"] == {}


# -- the archives --


def _zip(files: dict[str, bytes], **install: Any) -> tuple[bytes, Released]:
    data = packed(files)
    given = Install("archive", install.get("to", ""), install.get("start", ""), tuple(install.get("take", ())))
    digest = hashlib.sha256(data).hexdigest()
    return data, Released(
        "switch", "1", None, "a.zip", "https://files.example.org/a.zip", len(data), digest, install=given
    )


def test_an_archive_laid_out_like_the_card_is_served_as_its_author_made_it() -> None:
    data, file = _zip({"atmosphere/contents/42/exefs.nsp": b"module", "README.md": b"hello"}, take=["atmosphere/"])
    made = pack(data, file, "org.example.lamp")
    assert made.data == data and [one.path for one in made.package.manifest or ()] == [
        "/atmosphere/contents/42/exefs.nsp"
    ]


def test_an_archive_that_starts_elsewhere_is_laid_out_again() -> None:
    data, file = _zip(
        {"Lamp-1/atmosphere/a.bin": b"a", "Lamp-1/doc/b": b"b", "other": b"c"}, start="Lamp-1/", take=["atmosphere/"]
    )
    made = pack(data, file, "org.example.lamp")
    with zipfile.ZipFile(io.BytesIO(made.data)) as archive:
        assert archive.namelist() == ["atmosphere/a.bin"] and archive.read("atmosphere/a.bin") == b"a"
    assert made.package.sha256 == hashlib.sha256(made.data).hexdigest()


def test_a_program_alone_in_its_archive_is_served_alone() -> None:
    data, file = _zip({"switch/Lamp/Lamp.nro": nro(), "LICENSE": b"MIT"}, take=["switch/"])
    made = pack(data, file, "org.example.lamp")
    assert made.data == nro() and made.package.path == "/switch/org.example.lamp/org.example.lamp.nro"
    data, file = _zip({"switch/.overlays/lamp.ovl": nro()})
    assert pack(data, file, "org.example.lamp").package.path == "/switch/.overlays/lamp.ovl"


def test_an_archive_that_writes_elsewhere_is_shown_and_not_served() -> None:
    data, file = _zip({"switch/Lamp/Lamp.nro": nro(), "config/lamp.ini": b"x"})
    with pytest.raises(Unservable) as caught:
        pack(data, file, "org.example.lamp")
    assert caught.value.path == "config/lamp.ini"


@pytest.mark.parametrize("name", ["../evil.nro", "/evil.nro", "switch/../../evil.nro", "C:/evil.nro"])
def test_an_archive_with_a_name_that_leaves_the_card_is_refused(name: str) -> None:
    data, file = _zip({name: b"x", "atmosphere/a": b"a"})
    with pytest.raises(Unservable, match="not safe"):
        pack(data, file, "org.example.lamp")


def test_a_link_a_bomb_and_a_damaged_archive_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        link = zipfile.ZipInfo("atmosphere/link")
        link.external_attr = 0o120777 << 16
        archive.writestr(link, "/etc/passwd")
    _, file = _zip({"a": b"a"})
    with pytest.raises(Unservable, match="not safe"):
        pack(out.getvalue(), file, "org.example.lamp")
    with pytest.raises(Unservable, match="damaged"):
        pack(b"PK nothing", file, "org.example.lamp")
    data, file = _zip({"atmosphere/a": b"a" * 100})
    monkeypatch.setattr("lantern_bridge.homebrew_packages.MAX_UNPACKED", 99)
    with pytest.raises(Unservable, match="too big"):
        pack(data, file, "org.example.lamp")


def test_what_cannot_be_served_is_said_without_a_download(tmp_path: Path) -> None:
    host = Host()
    archive = {"how": "archive", "take": ["switch/"]}
    host.app("seven", b"7z", file_name="seven.7z", install=archive)
    host.app("by-hand", install=None)
    host.app("root-menu", install={"how": "file", "to": "hbmenu.nro"})
    host.publish()
    service, _ = served(tmp_path, host)
    service.pass_()
    for ident in host.sheets:
        service.choose(KEY, ident)
    service.pass_()
    why = {app.row.id: app.why for app in service.apps(only(service))}
    assert "7z" in why["seven"] and "installed by hand" in why["by-hand"] and "installed by hand" in why["root-menu"]
    assert not any("files.example.org" in one for one in host.asked)


# -- the pages' part --


def test_the_similar_ones_come_best_rated_first(tmp_path: Path) -> None:
    host = Host()
    for ident, level, risks in (
        ("a-lamp", "valley", []),
        ("b-lamp", "summit", [BRICK]),
        ("c-lamp", "summit", []),
        ("d-lamp", "ridge", []),
    ):
        host.app(ident, level=level, risks=risks)
    host.app("other", category="games")
    host.app("said", links={"similar": [{"id": "other"}, {"id": "nowhere"}]})
    host.publish()
    service, _ = served(tmp_path, host)
    service.pass_()
    shelf = only(service)
    found = service.similar(shelf, service.sheet(shelf, "a-lamp"))
    assert [app.row.id for app in found][:3] == ["c-lamp", "b-lamp", "d-lamp"]
    assert [app.row.id for app in service.similar(shelf, service.sheet(shelf, "said"))] == ["other"]


def test_a_text_is_read_once_in_the_language_asked_and_english_stands_for_it(tmp_path: Path) -> None:
    host = _host()
    host.texts = {"fr": {"What paper-lamp does": "Ce que fait la lampe"}}
    host.publish()
    service, _ = served(tmp_path, host)
    service.pass_()
    for _ in range(2):
        said = {app.row.id: app.summary for app in service.apps(only(service), "fr-CA")}
    assert said == {"paper-lamp": "Ce que fait la lampe", "tide-clock": "What tide-clock does"}
    assert host.asked[f"{host.base}text/fr/apps-switch.json"] == 1
    assert service.apps(only(service), "de")[0].summary == "What paper-lamp does"


def _french(host: Host, **texts: str) -> None:
    host.texts = {"fr": {"What paper-lamp does": "Ce que fait la lampe", **texts}}
    host.publish()


def test_the_texts_of_a_console_s_homebrew_are_read_once_for_all_of_them(tmp_path: Path) -> None:
    host = _host()
    host.grouped = True
    _french(host, Light="Lumière")
    service, _ = served(tmp_path, host)
    service.pass_()
    shelf = only(service)
    for ident in ("paper-lamp", "tide-clock", "paper-lamp"):
        assert service.texts(shelf, ident, "fr-CA")["Light"] == "Lumière"
    assert service.texts(shelf, "paper-lamp", "de") == {}
    assert host.asked[f"{host.base}text/fr/sheets-switch.json"] == 1
    assert not [address for address in host.asked if "/text/fr/app/" in address]
    again, _ = served(tmp_path, host)  # the copy on the disk serves the next start
    assert again.texts(only(again), "tide-clock", "fr")["Light"] == "Lumière"
    assert host.asked[f"{host.base}text/fr/sheets-switch.json"] == 1


def test_a_source_that_does_not_group_its_texts_is_read_homebrew_by_homebrew(tmp_path: Path) -> None:
    host = _host()
    _french(host, Light="Lumière")
    host.pages[f"{host.base}text/fr/sheets-switch.json"] = b'{"schema": 1, "texts": {"Light": "never asked"}}'
    service, _ = served(tmp_path, host)
    service.pass_()
    shelf = only(service)
    for _ in range(2):
        assert service.texts(shelf, "paper-lamp", "fr")["Light"] == "Lumière"
    assert host.asked[f"{host.base}text/fr/app/paper-lamp.json"] == 1
    assert f"{host.base}text/fr/sheets-switch.json" not in host.asked


def test_a_source_that_starts_grouping_its_texts_leaves_no_file_for_each_homebrew(tmp_path: Path) -> None:
    host, clock = _host(), Clock()
    _french(host, Light="Lumière")
    service, _ = served(tmp_path, host, clock=clock)
    service.pass_()
    shelf = only(service)
    assert service.apps(shelf, "fr")[0].summary == "Ce que fait la lampe"
    assert service.texts(shelf, "paper-lamp", "fr") and service.texts(shelf, "tide-clock", "fr")
    assert len(list(shelf.folder.glob("text-fr-*.json"))) == 3
    host.grouped = True
    _french(host, Light="Lueur")
    clock.now += 86_400
    service.pass_()
    assert service.texts(shelf, "paper-lamp", "fr")["Light"] == "Lueur"
    kept = sorted(one.name.rsplit("-", 1)[0] for one in shelf.folder.glob("text*.json"))
    assert kept == ["text-fr-list-switch", "texts-fr-switch"]
    assert service.apps(shelf, "fr")[0].summary == "Ce que fait la lampe"


def test_a_source_that_does_not_answer_leaves_the_last_texts_it_gave(tmp_path: Path) -> None:
    host, clock = _host(), Clock()
    host.grouped = True
    _french(host, Light="Lumière")
    service, _ = served(tmp_path, host, clock=clock)
    service.pass_()
    shelf = only(service)
    assert service.texts(shelf, "paper-lamp", "fr")["Light"] == "Lumière"
    assert service.apps(shelf, "fr")[0].summary == "Ce que fait la lampe"
    host.app("reed-flute")  # the list moves, and so do the marks of its texts
    _french(host, Light="Lueur")
    clock.now += 86_400
    service.pass_()
    texts = [address for address in host.pages if "/text/" in address]
    host.answer = lambda request, address: httpx.Response(503) if address in texts else None
    for _ in range(3):
        assert service.texts(shelf, "paper-lamp", "fr")["Light"] == "Lumière"
        assert service.apps(shelf, "fr")[0].summary == "Ce que fait la lampe"
    assert [host.asked[address] for address in texts] == [2, 2]  # not asked for again at every page
    host.answer = lambda request, address: None
    clock.now += 601
    assert service.texts(shelf, "paper-lamp", "fr")["Light"] == "Lueur"
    assert service.texts(shelf, "reed-flute", "fr")["Light"] == "Lueur"
    assert len(list(shelf.folder.glob("texts-fr-switch-*.json"))) == 1


def test_a_file_of_texts_too_big_or_broken_is_english(tmp_path: Path) -> None:
    host = _host()
    host.grouped = True
    _french(host)
    address = f"{host.base}text/fr/sheets-switch.json"
    host.pages[address] = b'{"schema": 1, "texts": {"Light": "' + b"x" * (4 << 20) + b'"}}'
    service, _ = served(tmp_path, host)
    service.pass_()
    shelf = only(service)
    assert service.texts(shelf, "paper-lamp", "fr") == {}
    assert not list(shelf.folder.glob("texts-*.json"))
    host.pages[address] = b'{"schema": 2, "texts": {"Light": "Lueur"}}'
    service.recheck()
    assert service.texts(shelf, "paper-lamp", "fr") == {}


def test_a_homebrew_of_two_consoles_reads_the_texts_of_its_first(tmp_path: Path) -> None:
    host = Host()
    sheet = host.app("paper-lamp")
    host.app("paper-lamp", console="switch2", files=sheet["files"])
    host.grouped = True
    _french(host, Light="Lumière")
    service, _ = served(tmp_path, host)
    service.pass_()
    assert service.texts(only(service), "paper-lamp", "fr")["Light"] == "Lumière"
    assert host.asked[f"{host.base}text/fr/sheets-switch.json"] == 1
    assert f"{host.base}text/fr/sheets-switch2.json" not in host.asked


def test_a_picture_is_kept_and_served_from_here_when_it_is_one(tmp_path: Path) -> None:
    host = _host(
        "paper-lamp", pictures={"icon": {"file": "p/lamp.png"}, "shots": [{"file": "p/1.png"}, {"file": "p/2.png"}]}
    )
    host.pages |= {f"{host.base}p/lamp.png": PNG, f"{host.base}p/1.png": b"<svg onload=x>"}
    service, library = served(tmp_path, host)
    service.pass_()
    shelf = only(service)
    assert service.shown(shelf, "paper-lamp") is not None and service.shown(shelf, "tide-clock") is None
    service.choose(KEY, "paper-lamp")
    service.pass_()
    [entry] = _entries(library).values()
    assert entry.icon is not None and entry.icon.url.startswith("/api/lantern/v1/media/") and not entry.screenshots
    assert host.asked[f"{host.base}p/lamp.png"] == 1


LAMP = {"icon": {"file": "pictures/paper-lamp/icon.png"}, "shots": [{"file": "pictures/paper-lamp/1.png"}]}


def _moved(host: Host, place: str) -> None:
    host.more["pictures"] = place
    host.publish()


def test_pictures_kept_on_another_host_are_read_there(tmp_path: Path) -> None:
    host = _host("paper-lamp", pictures=LAMP)
    _moved(host, "https://pictures.example.org/")
    host.pages |= {
        "https://pictures.example.org/pictures/paper-lamp/icon.png": PNG,
        "https://pictures.example.org/pictures/paper-lamp/1.png": PNG + b"1",
    }
    service, library = served(tmp_path, host)
    service.pass_()
    shelf = only(service)
    assert shelf.picture_address("a b/~c.png") == "https://pictures.example.org/a%20b/~c.png"
    assert service.shown(shelf, "paper-lamp") is not None
    service.choose(KEY, "paper-lamp")
    service.pass_()
    assert service.shown(shelf, "paper-lamp", 0) is not None
    [entry] = _entries(library).values()
    assert entry.icon is not None and entry.icon.url.startswith("/api/lantern/v1/media/")
    assert entry.screenshots is not None and len(entry.screenshots) == 1
    assert host.asked["https://pictures.example.org/pictures/paper-lamp/icon.png"] == 1
    assert not any(address.startswith(f"{host.base}pictures/") for address in host.asked)


@pytest.mark.parametrize("place", ["", "../", "kept/"])
def test_pictures_in_a_folder_of_the_source_are_read_as_before(tmp_path: Path, place: str) -> None:
    host = Host("https://homebrew.example.org/api/1/source.json")
    host.app("paper-lamp", pictures=LAMP)
    _moved(host, place)
    address = str(httpx.URL(host.base).join(place + "pictures/paper-lamp/icon.png"))
    host.pages[address] = PNG
    service, _ = served(tmp_path, host)
    service.pass_()
    assert service.shown(only(service), "paper-lamp") is not None and host.asked[address] == 1


def test_a_source_that_moves_its_pictures_keeps_those_already_here(tmp_path: Path) -> None:
    host, clock = _host("paper-lamp", pictures=LAMP), Clock()
    host.pages[f"{host.base}pictures/paper-lamp/icon.png"] = PNG
    service, _ = served(tmp_path, host, clock=clock)
    service.pass_()
    first = service.shown(only(service), "paper-lamp")
    del host.pages[f"{host.base}pictures/paper-lamp/icon.png"]
    _moved(host, "https://pictures.example.org/")
    host.pages["https://pictures.example.org/pictures/paper-lamp/icon.png"] = PNG
    clock.now += 86400
    service.pass_()
    again = service.shown(only(service), "paper-lamp")
    assert first is not None and again is not None and again.path == first.path
    assert "https://pictures.example.org/pictures/paper-lamp/icon.png" not in host.asked
    clock.now += 40 * 86400  # the copy is old: it is asked again, where the pictures are now
    assert service.shown(only(service), "paper-lamp") is not None
    assert host.asked["https://pictures.example.org/pictures/paper-lamp/icon.png"] == 1


def test_pictures_on_another_host_are_never_on_a_machine_of_the_house(tmp_path: Path) -> None:
    host = _host("paper-lamp", pictures=LAMP)
    _moved(host, "https://pictures.example.org/")
    host.places |= {"homebrew.example.org": [HOUSE], "pictures.example.org": [HOUSE]}
    host.pages["https://pictures.example.org/pictures/paper-lamp/icon.png"] = PNG
    service, _ = served(tmp_path, host, HomebrewSource(host.url, local=True))
    service.pass_()
    shelf = only(service)
    assert shelf.source is not None and shelf.source.elsewhere
    assert service.shown(shelf, "paper-lamp") is None
    assert "https://pictures.example.org/pictures/paper-lamp/icon.png" not in host.asked


def test_a_source_that_left_the_settings_leaves_the_disk(tmp_path: Path) -> None:
    host = _host()
    service, _ = served(tmp_path, host)
    service.pass_()
    assert only(service).folder.is_dir()
    other = Host("https://other.example.net/source.json")
    other.app("big-lamp")
    other.publish()
    left, _ = served(tmp_path, other)
    left.pass_()
    assert not (tmp_path / "homebrew" / "sources" / KEY).exists()


# -- the settings --


def test_bivouac_is_there_by_default_and_only_turned_off() -> None:
    config = Config(uid=UID)
    assert config.homebrew_sources == [HomebrewSource(BIVOUAC)] and "homebrew_sources" not in config.to_toml()
    text = config.to_toml()
    other = '\n[[homebrew_sources]]\nurl = "https://homebrew.example.org"\nmode = "all"\nconsoles = ["switch2"]\n'
    added = parse_text(text + other)
    assert [one.url for one in added.homebrew_sources] == [BIVOUAC, SOURCE]
    assert added.homebrew_sources[1] == HomebrewSource(SOURCE, mode="all", consoles=("switch2",))
    off = parse_text(text + f'\n[[homebrew_sources]]\nurl = "{BIVOUAC}"\nenabled = false\n')
    assert off.homebrew_sources == [HomebrewSource(BIVOUAC, enabled=False)]
    assert parse_text(off.to_toml()).homebrew_sources == off.homebrew_sources


@pytest.mark.parametrize(
    "wrong",
    [
        'url = "http://a.example"',
        'url = "https://a.example"\nmode = "some"',
        'url = "https://a.example"\nlevel = "top"',
        'url = "https://a.example"\nenabled = 1',
        'url = "https://a.example"\nconsoles = ["ps5"]',
    ],
)
def test_a_wrong_source_is_refused(wrong: str) -> None:
    with pytest.raises(ConfigError, match="homebrew_sources"):
        parse_text(Config(uid=UID).to_toml() + "\n[[homebrew_sources]]\n" + wrong + "\n")


def test_a_source_that_is_off_is_neither_read_nor_served(tmp_path: Path) -> None:
    host = _host()
    service, library = served(tmp_path, host, HomebrewSource(SOURCE, enabled=False, mode="all", level=""))
    service.pass_()
    assert not host.asked and not _entries(library)
    with pytest.raises(SourceError):
        service.choose(KEY, "paper-lamp")


# -- waiting for a person -----------------------------------------------------------------------------------


def _asking(tmp_path: Path) -> tuple[Host, Clock, Any, Any, list[tuple[Any, ...]]]:
    host, clock = _host("paper-lamp"), Clock()
    service, library = served(tmp_path, host, clock=clock)
    said: list[tuple[Any, ...]] = []
    service.event = lambda *line: said.append(line)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    service.pass_()
    service.set_asks(KEY, "paper-lamp", True)
    _release(host, clock, service, "2.0", "brighter")
    return host, clock, service, library, said


def _shown(service: Any) -> str:
    return token(service.served[KEY]["paper-lamp"].waiting.get("packages", []))


def test_a_new_version_waits_for_a_person_and_the_consoles_keep_theirs(tmp_path: Path) -> None:
    host, clock, service, library, said = _asking(tmp_path)
    old = _entries(library)[PAPER]
    assert old.version == "1.0" and _data(library, old) == nro("paper-lamp")
    assert [app.waiting for _, app in service.waiting()] == ["2.0"]
    assert said == [("homebrew_waiting", PAPER, "2.0")]
    clock.now += 25 * 3600
    service.pass_()
    assert len(said) == 1  # said once

    service, library = served(tmp_path, host, clock=clock)  # a restart does not forget, and keeps the file
    service.pass_()
    assert _entries(library)[PAPER].build == old.build and [app.waiting for _, app in service.waiting()] == ["2.0"]
    assert not service.approve(KEY, "paper-lamp", "sha256")  # not what was shown
    shown = _shown(service)
    assert service.approve(KEY, "paper-lamp", shown) and not service.approve(KEY, "paper-lamp", shown)
    new = _entries(library)[PAPER]
    assert new.version == "2.0" and new.build > old.build and _data(library, new) == nro("brighter")
    assert service.go_back(KEY, "paper-lamp", _kept(service))
    assert _entries(library)[PAPER].version == "1.0"


def test_a_homebrew_that_no_longer_asks_serves_what_waited(tmp_path: Path) -> None:
    _, _, service, library, _ = _asking(tmp_path)
    service.set_asks(KEY, "paper-lamp", False)
    assert _entries(library)[PAPER].version == "2.0" and not service.waiting()


def test_a_version_taken_back_by_its_author_waits_no_longer(tmp_path: Path) -> None:
    host, clock, service, library, _ = _asking(tmp_path)
    _release(host, clock, service, "1.0", "paper-lamp")
    assert not service.waiting() and _entries(library)[PAPER].version == "1.0"
