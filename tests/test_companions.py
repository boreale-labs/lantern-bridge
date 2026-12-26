# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The accounts of the main bridge are copied to another one of the same owner, and its consoles go on there."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from lantern import LanternClient, LanternError
from lantern.client.httpx_transport import HttpxTransport
from lantern.errors import NotFound, Unavailable
from lantern.models import Companion, RatingCap
from lantern.signatures import DeviceKey

from lantern_bridge import people
from lantern_bridge.actions import Refused
from lantern_bridge.companions import PLAIN, Companions
from lantern_bridge.config import ConfigError, LanternSource, MailPlan, Source, load, save
from lantern_bridge.copied import GONE, HERE, SILENT, Copied, read_said
from lantern_bridge.sources.lantern import ACCOUNTS, INVITATION
from lantern_bridge.sources.tinfoil import UpstreamError
from neighbourhood import Bridge, Net, net  # noqa: F401  (a fixture)

CHILD = RatingCap(system="pegi", age=12, unrated="hide")


class Pair:
    """`home`, whose accounts are copied to `cabin`."""

    def __init__(self, net: Net, folder: Path) -> None:  # noqa: F811
        self.net = net
        self.cabin = Bridge(net, folder, "cabin")
        self.home = Bridge(net, folder, "home", reads=("cabin",))
        self.home.join(self.cabin, "home")
        config = self.home.runtime.config
        at = next(n for n, s in enumerate(config.sources) if s.id == "cabin")
        source = config.sources[at]
        assert isinstance(source, LanternSource)
        config.sources[at] = replace(source, companion=True)
        self.companions.configure(self.home.runtime, self.home.accounts)

    @property
    def companions(self) -> Companions:
        found: Companions = self.home.app.state.runtime.companions
        return found

    @property
    def copied(self) -> Copied:
        found: Copied = self.cabin.app.state.runtime.copied
        return found

    def turn(self) -> None:
        for one in self.companions.places.values():
            one.due = float("-inf")
        self.companions.turn()

    def accept(self) -> None:
        self.turn()
        assert self.copied.accept(self.copied.waiting()[0].device) is not None
        self.turn()

    def console(self, user: str, name: str = "Handheld", scopes: tuple[str, ...] = ("library", "saves")) -> Any:
        """A console of `home`: its client, and the id of its device."""
        return paired(self.net, self.home, self.home.invite(user, scopes), name, scopes)


def _named(source: Source) -> LanternSource:
    assert isinstance(source, LanternSource)
    return replace(source, companion=True)


def _book(bridge: Bridge) -> Companions:
    found = bridge.runtime.companions
    assert found is not None
    return found


def paired(net: Net, bridge: Bridge, code: str, name: str, scopes: tuple[str, ...]) -> LanternClient:  # noqa: F811
    transport = HttpxTransport(httpx.Client(transport=net))
    at = f"https://{bridge.name}/"
    stranger = LanternClient(at, transport=transport)
    record = stranger.wait_for_pairing(stranger.pair(name, list(scopes), invitation=code), sleep=lambda _s: None)

    key = DeviceKey.from_b64(record.key) if record.key is not None else None
    return LanternClient(at, token=record.token, key=key, transport=transport)


def told(console: LanternClient) -> list[Companion]:
    """The other servers a console is told of: a server that has none to tell says that it does not do it."""
    try:
        return console.companions()
    except NotFound:
        return []


@pytest.fixture
def pair(net: Net, tmp_path: Path) -> Pair:  # noqa: F811
    return Pair(net, tmp_path)


# -- the accounts ----------------------------------------------------------------------------------------------------


def test_nothing_is_copied_before_somebody_accepts(pair: Pair) -> None:
    pair.home.accounts.create_user("mia", ("library",))
    pair.turn()
    assert pair.cabin.accounts.user("mia") is None
    assert pair.companions.places["cabin"].state == "waiting"
    assert [m.name for m in pair.copied.waiting()] == ["Bridge home"]
    assert not (pair.cabin.runtime.state_dir / "copied.json").exists()


def test_the_accounts_follow(pair: Pair) -> None:
    home, cabin = pair.home.accounts, pair.cabin.accounts
    home.create_user("mia", ("library", "saves", "admin"))
    home.update_user("mia", rating_cap=CHILD)
    home.create_user("boss", ("admin",))  # it plays nowhere
    pair.accept()
    mia = cabin.user("mia")
    assert (mia.scopes, mia.rating_cap, mia.state) == (("library", "saves"), CHILD, "active")
    assert cabin.user("boss") is None
    home.update_user("mia", scopes=("library",), rating_cap=None, state="frozen")
    pair.companions.turn()  # at the next look, and not in a minute
    mia = cabin.user("mia")
    assert (mia.scopes, mia.rating_cap, mia.state) == (("library",), None, "frozen")
    home.update_user("mia", state="active")
    pair.companions.turn()
    assert cabin.user("mia").state == "active"


def test_a_copied_account_changes_on_the_main_bridge_alone(pair: Pair) -> None:
    pair.home.accounts.create_user("mia", ("library",))
    pair.accept()
    runtime, lantern, mia = pair.cabin.runtime, pair.cabin.lantern, pair.cabin.accounts.user("mia")
    with pytest.raises(Refused, match="main bridge"):
        people.change_account(pair.cabin.accounts, runtime, mia, scopes=("library", "saves"), role="admin")
    with pytest.raises(Refused, match="main bridge"):
        people.delete_account(lantern, runtime, mia, role="admin")
    with pytest.raises(Refused, match="main bridge"):
        people.set_accounts_state(lantern, runtime, ["mia"], "frozen")
    pair.cabin.accounts.create_user("guest", ("library",))
    assert people.set_accounts_state(lantern, runtime, ["mia", "guest"], "frozen") == ["guest"]
    main = pair.copied.main
    assert main is not None
    pair.copied.refuse(main.device)  # the copy stops: the account stays, and is ours
    assert people.set_accounts_state(lantern, runtime, ["mia"], "frozen") == ["mia"]


def test_an_account_of_the_same_name_is_left_alone(pair: Pair) -> None:
    pair.home.accounts.create_user("mia", ("library", "saves"))
    pair.home.accounts.create_user("Leo", ("library",))
    pair.cabin.accounts.create_user("mia", ("library",))
    pair.cabin.accounts.create_user("leo", ("library",))
    pair.accept()
    assert pair.cabin.accounts.user("mia").scopes == ("library",)
    assert pair.companions.places["cabin"].clashes == ["Leo", "mia"]
    assert pair.companions.companions("mia", "") == []
    assert not pair.copied.same("Leo")  # its capitals differ: nobody could tell them apart
    assert pair.copied.same("mia")
    pair.turn()
    assert pair.cabin.accounts.user("mia").scopes == ("library", "saves")
    assert [c.name for c in pair.companions.companions("mia", "")] == ["Bridge cabin"]


def made(bridge: Bridge, name: str, created: str) -> None:
    """An account, made at that time."""
    bridge.accounts.create_user(name, ("library",))
    bridge.accounts._db.execute("UPDATE users SET created = ? WHERE name = ?", (created, name))


def test_a_deleted_account_is_frozen_and_kept(pair: Pair) -> None:
    made(pair.home, "mia", "2026-01-01T00:00:00Z")
    pair.accept()
    pair.home.accounts.delete_user("mia")
    pair.turn()
    main = pair.copied.main
    assert main is not None
    assert pair.cabin.accounts.user("mia").state == "frozen"
    assert main.gone == ["mia"]
    made(pair.home, "mia", "2026-01-01T00:00:00Z")  # the same one, brought back
    pair.turn()
    assert pair.cabin.accounts.user("mia").state == "active"
    pair.home.accounts.delete_user("mia")
    pair.turn()
    mia = pair.cabin.accounts.user("mia")
    people.delete_account(pair.cabin.lantern, pair.cabin.runtime, mia, role="admin")  # somebody decided
    assert main.accounts == {}


@pytest.mark.parametrize("seen", [True, False], ids=["seen deleted", "between two words"])
def test_an_account_made_again_under_a_name_waits_for_somebody_to_say_who_it_is(pair: Pair, seen: bool) -> None:
    made(pair.home, "mia", "2026-01-01T00:00:00Z")
    pair.accept()
    pair.home.accounts.delete_user("mia")
    if seen:
        pair.turn()
    made(pair.home, "mia", "2026-02-01T00:00:00Z")
    pair.turn()
    main = pair.copied.main
    assert main is not None
    assert pair.cabin.accounts.user("mia").state == "frozen"  # what it holds is somebody else's
    assert (main.clashes, main.gone) == (["mia"], [])
    assert pair.companions.companions("mia", "") == []
    pair.turn()
    assert pair.cabin.accounts.user("mia").state == "frozen"
    assert Copied(pair.cabin.runtime.state_dir).main.since == {"mia": "2026-01-01T00:00:00Z"}  # type: ignore[union-attr]
    assert pair.copied.same("mia")
    pair.turn()
    assert (pair.cabin.accounts.user("mia").state, main.clashes) == ("active", [])
    assert main.since == {"mia": "2026-02-01T00:00:00Z"}


def test_the_state_comes_back_after_a_restart(pair: Pair) -> None:
    pair.home.accounts.create_user("mia", ("library",))
    pair.accept()
    path = pair.cabin.runtime.state_dir / "copied.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["later"], document["bridges"][0]["hue"] = 1, "blue"
    path.write_text(json.dumps(document), encoding="utf-8")
    again = Copied(path.parent)
    assert again.holds("mia") == "Bridge home"
    assert again.main is not None
    assert again.main.accounts == {"mia": HERE}
    again.refuse(again.main.device)
    kept = json.loads(path.read_text(encoding="utf-8"))
    assert (kept["later"], kept["bridges"][0]["hue"], kept["bridges"][0]["state"]) == (1, "blue", "refused")


@pytest.mark.parametrize("text", ["{", "[]", '{"schema": 2, "bridges": []}', '{"schema": 1}'])
def test_a_file_that_cannot_be_read_is_left_as_it_is(pair: Pair, text: str) -> None:
    path = pair.cabin.runtime.state_dir / "copied.json"
    path.write_text(text, encoding="utf-8")
    copied = Copied(path.parent)
    assert copied.locked is not None
    device = pair.cabin.accounts.devices("home")[0]
    said = copied.note(device, {"schema": 1, "uid": "x" * 22, "number": 0, "accounts": []}, uid="y", name="z")
    assert said is not None
    assert said["state"] == "refused"
    assert path.read_text(encoding="utf-8") == text


def test_one_main_bridge_and_no_chain(pair: Pair, net: Net, tmp_path: Path) -> None:  # noqa: F811
    pair.accept()
    third = Bridge(net, tmp_path, "third", reads=("cabin",))
    third.join(pair.cabin, "third")
    config = third.runtime.config
    config.sources[1] = _named(config.sources[1])
    book = _book(third)
    book.configure(third.runtime, third.accounts)
    book.turn()
    with pytest.raises(Refused, match="stop that first"):
        pair.copied.accept(pair.copied.waiting()[0].device)
    mine = pair.cabin.runtime.config.sources
    mine.append(LanternSource("other", "https://other/", companion=True))
    pair.turn()
    assert pair.companions.places["cabin"].state == "itself"


def test_the_old_machine_is_not_followed(pair: Pair) -> None:
    pair.home.accounts.create_user("mia", ("library",))
    pair.accept()
    main = pair.copied.main
    assert main is not None
    main.number = 2  # the one that took its place said so
    pair.home.accounts.update_user("mia", state="frozen")
    pair.turn()
    assert pair.companions.places["cabin"].state == "superseded"
    assert pair.cabin.accounts.user("mia").state == "active"
    assert pair.companions.companions("mia", "") == []


def test_what_is_said_is_whole_or_nothing() -> None:
    good = {"name": "mia", "scopes": ["library", "admin", "new.right"], "state": "active"}
    base: dict[str, Any] = {"schema": 1, "uid": "u", "number": 0, "accounts": [good], "later": True}
    said = read_said(base)
    assert said is not None
    assert said.people[0].scopes == ("library",)
    for wrong in (
        {**base, "schema": 2},
        {**base, "accounts": None},
        {**base, "number": True},
        {**base, "accounts": [good, {**good, "name": "MIA"}]},
        {**base, "accounts": [{**good, "name": "../etc"}]},
        {**base, "accounts": [{**good, "rating_cap": "twelve"}]},
        {**base, "accounts": [{"name": "mia"}]},
    ):
        assert read_said(wrong) is None
    unknown = read_said({**base, "accounts": [{**good, "state": "resting"}]})
    assert unknown is not None
    assert unknown.people[0].frozen  # a state of later lets nobody in


# -- the consoles ----------------------------------------------------------------------------------------------------


def test_a_console_goes_on_there(pair: Pair) -> None:
    console = pair.console("mia")
    pair.accept()
    there = told(console)
    assert [(c.uid, c.name, c.urls) for c in there] == [
        (pair.cabin.runtime.config.uid, "Bridge cabin", ["https://cabin"])
    ]
    asked = console.companion_invitation(there[0].uid)
    assert set(asked.scopes) == {"library", "saves"}
    second = paired(pair.net, pair.cabin, asked.code, "Handheld", ("library", "saves"))
    assert second.handshake().account.name == "mia"
    # nothing keeps the code: neither a file nor the journal
    for bridge in (pair.home, pair.cabin):
        for path in bridge.runtime.state_dir.glob("*.json"):
            assert asked.code not in path.read_text(encoding="utf-8")


def test_a_console_suspended_there_stays_so_when_something_else_changes(pair: Pair) -> None:
    console = pair.console("mia")
    pair.accept()
    code = console.companion_invitation(told(console)[0].uid).code
    paired(pair.net, pair.cabin, code, "Handheld", ("library", "saves"))
    device = pair.home.accounts.devices("mia")[0]

    def there() -> Any:
        return pair.cabin.accounts.devices("mia")[0]

    pair.companions.turn()
    pair.cabin.accounts.update_device(there().id, suspended=True)
    pair.home.accounts.update_device(device.id, rating_cap=CHILD)
    pair.companions.turn()
    assert (there().suspended, there().rating_cap) == (True, CHILD)
    pair.home.accounts.update_device(device.id, suspended=True)
    pair.companions.turn()
    pair.home.accounts.update_device(device.id, suspended=False)
    pair.companions.turn()
    assert not there().suspended


def test_what_is_done_to_a_console_is_done_there_too(pair: Pair) -> None:
    console = pair.console("mia")
    pair.accept()
    code = console.companion_invitation(told(console)[0].uid).code
    paired(pair.net, pair.cabin, code, "Handheld", ("library", "saves"))
    device = pair.home.accounts.devices("mia")[0]

    def there() -> Any:
        return next(iter(pair.cabin.accounts.devices("mia")), None)

    pair.companions.turn()
    pair.home.accounts.update_device(device.id, suspended=True, rating_cap=CHILD, scopes=("library",))
    pair.companions.turn()
    assert (there().suspended, there().rating_cap, there().scopes) == (True, CHILD, ("library",))
    pair.home.accounts.update_device(device.id, suspended=False, rating_cap=None)
    pair.companions.turn()
    assert (there().suspended, there().rating_cap) == (False, None)
    pair.home.accounts.revoke(device.id)
    pair.companions.turn()
    assert there() is None
    main = pair.copied.main
    assert main is not None
    assert main.consoles == {}


def test_a_revocation_waits_for_a_bridge_that_is_off(pair: Pair) -> None:
    console = pair.console("mia")
    pair.accept()
    code = console.companion_invitation(told(console)[0].uid).code
    paired(pair.net, pair.cabin, code, "Handheld", ("library",))
    pair.companions.turn()
    pair.net.off.add("cabin")
    pair.home.accounts.revoke(pair.home.accounts.devices("mia")[0].id)
    pair.turn()
    assert pair.companions.places["cabin"].error
    assert pair.cabin.accounts.devices("mia")
    pair.net.off.clear()
    pair.turn()
    assert pair.cabin.accounts.devices("mia") == []


def test_a_console_that_pairs_again_leaves_no_second_one(pair: Pair) -> None:
    console = pair.console("mia")
    pair.accept()
    there = told(console)[0]
    first = console.companion_invitation(there.uid).code
    second = console.companion_invitation(there.uid).code
    with pytest.raises(LanternError):  # the first one was never used: it is over
        paired(pair.net, pair.cabin, first, "Handheld", ("library",))
    paired(pair.net, pair.cabin, second, "Handheld", ("library",))
    paired(pair.net, pair.cabin, console.companion_invitation(there.uid).code, "Handheld", ("library",))
    pair.turn()
    assert len(pair.cabin.accounts.devices("mia")) == 1


def test_an_invitation_opens_no_more_than_the_account(pair: Pair) -> None:
    console = pair.console("mia", scopes=("library", "saves", "admin"))
    pair.accept()
    device = pair.home.accounts.devices("mia")[0]
    asked = pair.copied.invite(
        pair.cabin.accounts.devices("home")[0],
        {"schema": 1, "user": "mia", "device": device.id, "scopes": ["library", "admin", "messages"]},
    )
    assert asked is not None
    made = next(i for i in pair.cabin.accounts.invitations() if i.user == "mia")
    assert (made.scopes, made.devices) == (("library",), 1)
    assert "admin" not in console.companion_invitation(told(console)[0].uid).scopes


def test_the_other_bridge_is_off(pair: Pair) -> None:
    console = pair.console("mia")
    pair.accept()
    there = told(console)[0]
    pair.net.off.add("cabin")
    pair.turn()
    assert told(console) == [there]  # it is named all the same: the console keeps it
    with pytest.raises(Unavailable):
        console.companion_invitation(there.uid)


def test_only_whose_account_is_there_is_told(pair: Pair) -> None:
    pair.accept()
    console = pair.console("mia")
    assert told(console) == []  # not copied yet
    pair.turn()
    there = told(console)
    assert len(there) == 1
    main = pair.copied.main
    assert main is not None
    pair.copied.refuse(main.device)
    with pytest.raises(Unavailable):
        console.companion_invitation(there[0].uid)
    pair.turn()
    assert told(console) == []
    with pytest.raises(NotFound):
        console.companion_invitation(there[0].uid)


def test_a_friend_is_never_told(net: Net, tmp_path: Path) -> None:  # noqa: F811
    path = tmp_path / "config.toml"
    config = Bridge(net, tmp_path, "home", friends=("cabin",)).runtime.config
    config.sources[1] = _named(config.sources[1])
    save(path, config)
    with pytest.raises(ConfigError, match="friend"):
        load(path)


def test_the_setting_is_kept(pair: Pair, tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save(path, pair.home.runtime.config)
    assert next(s for s in load(path).sources if isinstance(s, LanternSource)).companion


def test_a_bridge_read_over_http_is_not_told(pair: Pair) -> None:
    pair.accept()
    one = pair.companions.places["cabin"]
    one.source, one.looked = replace(one.source, url="http://192.0.2.7:8080/"), ("", float("-inf"))
    pair.companions._look(one)
    assert (one.urls, one.unnamed) == ((), PLAIN)
    assert not one.named


def test_the_address_it_gives_is_checked(pair: Pair, net: Net, tmp_path: Path) -> None:  # noqa: F811
    console = pair.console("mia")
    other = Bridge(net, tmp_path, "other")
    pair.accept()
    one = pair.companions.places["cabin"]
    one.shop.neighbour = replace(one.shop.neighbour, address="https://other/")
    pair.turn()
    assert [*told(console)[0].urls] == ["https://cabin"]  # another bridge answers there
    net.hosts["games.example.org"] = pair.cabin.client
    one.shop.neighbour = replace(one.shop.neighbour, address="https://games.example.org/")
    pair.turn()
    assert [*told(console)[0].urls] == ["https://games.example.org", "https://cabin"]
    assert other.runtime.config.uid != one.uid


def test_the_main_bridge_moved(pair: Pair, net: Net) -> None:  # noqa: F811
    """The consoles that came from it learn from the other bridge where it is; those of the other one learn nothing."""
    console = pair.console("mia")
    pair.home.runtime.config.mail = MailPlan(site="https://moved.example.org/")
    pair.accept()
    cabin = _book(pair.cabin)
    code = console.companion_invitation(told(console)[0].uid).code
    there = paired(net, pair.cabin, code, "Handheld", ("library",))
    local = paired(net, pair.cabin, pair.cabin.invite("guest"), "Tablet", ("library",))
    cabin.turn()
    assert told(there) == []  # nobody answers there yet
    net.hosts["moved.example.org"] = pair.home.client
    cabin._main = ("", float("-inf"))
    cabin.turn()
    assert [(c.uid, c.urls) for c in told(there)] == [(pair.home.runtime.config.uid, ["https://moved.example.org"])]
    assert told(local) == []
    with pytest.raises(Unavailable):
        there.companion_invitation(told(there)[0].uid)
    net.off.add("moved.example.org")
    cabin._main = ("https://moved.example.org/", float("-inf"))
    cabin.turn()
    assert len(told(there)) == 1  # down for a moment is not moved


def test_the_channel_refuses_strangers(pair: Pair) -> None:
    for path in (ACCOUNTS, INVITATION):
        assert pair.cabin.client.post(path, json={}).status_code == 401
    shop = pair.home.shop("cabin")
    with pytest.raises(UpstreamError, match="400"):
        shop.copy_accounts({"schema": 9})
    pair.turn()
    device = pair.cabin.accounts.devices("home")[0]
    ask = {"schema": 1, "user": "mia", "device": "d", "scopes": ["library"]}
    assert pair.copied.invite(device, ask) is None  # nobody accepted it


def test_a_silent_main_bridge_is_said(pair: Pair) -> None:
    pair.accept()
    main = pair.copied.main
    assert main is not None
    assert pair.copied.silent is False
    main.heard -= 2 * SILENT
    pair.copied._born -= 2 * SILENT
    now = pair.copied
    assert now.silent
    main.accounts["ghost"] = GONE
    assert pair.copied.holds("ghost") is None
