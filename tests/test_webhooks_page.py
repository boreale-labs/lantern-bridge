# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the webhooks: adding one, the question about an address of the house, and what can be done with it."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge import hook_health, webhooks
from lantern_bridge.admin import attention, hooks
from lantern_bridge.admin.i18n import FR
from lantern_bridge.app import make_app
from lantern_bridge.config import load
from lantern_bridge.hook_events import FAMILIES, TYPES
from lantern_bridge.hook_store import MAX_DESTINATIONS, MAX_NAME, OFF, Destination
from lantern_bridge.webhooks import Webhooks, _Answer
from test_admin import PASSWORD, _admin, _csrf

UID = "0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a"
OUT = "https://hooks.example.org/very-secret-path"
HOME = "http://home.example.org:8123/api/webhook/very-secret-path"
PAGE = "/admin/config/webhooks"
LIBRARY = {"event.library.added": "on"}


class Shelf:
    """A bridge whose engine does not run: the calls stay in its store, and names lead where the test says."""

    def __init__(self, tmp_path: Path, before: str = "") -> None:
        state = tmp_path / "state"
        state.mkdir()
        self.config = state / "config.toml"
        text = f'uid = "{UID}"\nname = "Shelf"\nannounce = false\natlas = false\nupdate_check = false\n{before}'
        self.config.write_text(text)
        self.app = make_app(load(self.config), state, config_path=self.config, run=False)
        self.engine: Webhooks = self.app.state.webhooks
        self.leads = {"hooks.example.org": "93.184.215.14", "home.example.org": "192.168.1.20"}
        self.engine._resolve = lambda host, _port: [self.leads[host]] if host in self.leads else _nowhere()
        self.client = _admin(TestClient(self.app, client=("127.0.0.1", 50000), follow_redirects=False))
        self.csrf = _csrf(self.client.get("/admin/config").text)

    def post(self, path: str = "", **fields: str) -> Any:
        return self.client.post(f"{PAGE}{path}", data={"csrf": self.csrf, **fields})

    def add(self, name: str = "Shelf script", url: str = OUT, **more: str) -> Destination:
        said = self.post(**{"name": name, "url": url, **LIBRARY, **more})
        assert said.status_code == 303, said.text
        found = self.engine.store.destination(said.headers["location"].split("/")[-1].split("?")[0])
        assert found is not None
        return found

    def only(self) -> Destination:
        (one,) = self.engine.store.destinations()
        return one


def _nowhere() -> list[str]:
    raise OSError("no such name")


@pytest.fixture
def shelf(tmp_path: Path) -> Iterator[Shelf]:
    one = Shelf(tmp_path)
    yield one
    one.engine.close()


def _said(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)).replace("&#39;", "'")


def test_the_settings_lead_to_an_empty_list_that_offers_the_first(shelf: Shelf) -> None:
    assert f'href="{PAGE}"' in shelf.client.get("/admin/config").text
    page = shelf.client.get(PAGE).text
    assert "No webhook yet" in page and f'href="{PAGE}/new"' in page
    form = shelf.client.get(f"{PAGE}/new").text
    assert set(re.findall(r'name="event\.([^"]+)"', form)) == set(TYPES)
    ticked = set(re.findall(r'name="event\.([^"]+)" checked', form))
    assert ticked == set(FAMILIES["library"])  # nothing that names somebody unless it is asked for
    assert "exact address" in form


def test_one_is_added_and_its_secret_is_shown_once(shelf: Shelf, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    one = shelf.add()
    assert one.types == {"library.added"} and one.agreed == frozenset() and one.enabled
    first, second = (shelf.client.get(f"{PAGE}/{one.id}").text for _ in range(2))
    assert one.secret in first and "not be shown again" in first
    assert one.secret not in second and "not be shown again" not in second
    pages = [first, second, *(shelf.client.get(p).text for p in (PAGE, f"{PAGE}/{one.id}/edit", "/admin/activity"))]
    for page in pages:
        assert "very-secret-path" not in page
    assert all("hooks.example.org" in page for page in pages[:4]) and "Shelf script" in pages[4]
    assert one.secret not in caplog.text and "very-secret-path" not in caplog.text


def test_the_secret_waits_for_whoever_made_it(shelf: Shelf) -> None:
    one = shelf.add()
    assert (
        one.secret not in shelf.client.get(f"{PAGE}/{one.id}?fragment=1").text
    )  # what follows the server never has it
    other = TestClient(shelf.app, client=("127.0.0.1", 50001), follow_redirects=False)
    other.post("/admin/login", data={"name": "boss", "password": PASSWORD})
    page = other.get(f"{PAGE}/{one.id}")
    assert page.status_code == 200 and one.secret not in page.text
    assert one.secret in shelf.client.get(f"{PAGE}/{one.id}").text


def test_an_address_of_the_house_is_asked_about_before_it_is_kept(shelf: Shelf) -> None:
    asked = shelf.post(name="Home Assistant", url=HOME, **LIBRARY)
    assert asked.status_code == 400 and shelf.engine.store.destinations() == []
    assert 'name="agree" value="192.168.1.20"' in asked.text and "fixed address" in asked.text
    assert 'value="Home Assistant"' in asked.text and f'value="{HOME}"' in asked.text  # nothing to type again
    wrong = shelf.post(name="Home Assistant", url=HOME, agree="192.168.1.21", **LIBRARY)
    assert wrong.status_code == 400 and shelf.engine.store.destinations() == []  # another machine is not this one
    one = shelf.add("Home Assistant", HOME, agree="192.168.1.20")
    assert one.agreed == {"192.168.1.20"}


def test_a_name_that_comes_to_lead_elsewhere_asks_again(shelf: Shelf) -> None:
    one = shelf.add("Home Assistant", HOME, agree="192.168.1.20")
    assert "Allow 192.168" not in shelf.client.get(f"{PAGE}/{one.id}").text
    shelf.leads["home.example.org"] = "192.168.1.30"
    assert 'name="agree" value="192.168.1.30"' in shelf.client.get(f"{PAGE}/{one.id}").text
    stale = shelf.post(f"/{one.id}/allow", agree="192.168.1.20")
    assert "m=" not in stale.headers["location"] and shelf.only().agreed == {"192.168.1.20"}
    done = shelf.post(f"/{one.id}/allow", agree="192.168.1.30")
    assert done.headers["location"].endswith("m=allowed") and shelf.only().agreed == {"192.168.1.30"}


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"name": ""}, f"Write a name of {MAX_NAME} characters at most."),
        ({"name": "x" * (MAX_NAME + 1)}, f"Write a name of {MAX_NAME} characters at most."),
        ({"url": "ftp://hooks.example.org/"}, None),
        ({"url": "https://me:hunter2@hooks.example.org/"}, None),
        ({"url": "https://nowhere.example.org/"}, "Its name leads nowhere from the bridge."),
        ({"url": "http://hooks.example.org/"}, "must start with https://"),
        ({"event.library.added": ""}, None),
        ({"event.no.such": "on"}, "Choose at least one event."),
    ],
)
def test_what_is_wrong_is_said_beside_its_field(shelf: Shelf, fields: dict[str, str], said: str | None) -> None:
    given = {"name": "Script", "url": OUT, **LIBRARY, **fields}
    if fields.get("event.library.added") == "":
        del given["event.library.added"]
        said = "Choose at least one event."
    page = shelf.post(**given)
    assert page.status_code == 400 and shelf.engine.store.destinations() == []
    assert "Nothing is saved yet" in page.text and 'class="error small" id="e-' in page.text
    assert (said or "address") in _said(page.text)


def test_there_is_an_end_to_how_many(shelf: Shelf) -> None:
    for n in range(MAX_DESTINATIONS):
        shelf.engine.store.add(f"Script {n}", f"{OUT}/{n}", ["library.added"])
    page = shelf.post(name="One more", url=OUT, **LIBRARY)
    assert page.status_code == 400 and f"There are {MAX_DESTINATIONS} webhooks already" in page.text


def test_changing_one_keeps_an_address_that_is_not_typed_again(shelf: Shelf) -> None:
    one = shelf.add("Home Assistant", HOME, agree="192.168.1.20")
    form = shelf.client.get(f"{PAGE}/{one.id}/edit").text
    assert "very-secret-path" not in form and "home.example.org" in form
    said = shelf.post(f"/{one.id}/edit", name="Living room", url="", **{"event.source.down": "on"})
    assert said.headers["location"].endswith("m=saved")
    now = shelf.only()
    assert (now.name, now.url, now.types, now.agreed) == (
        "Living room",
        HOME,
        frozenset({"source.down"}),
        frozenset({"192.168.1.20"}),
    )
    assert now.secret == one.secret
    shelf.post(f"/{one.id}/edit", name="Living room", url=OUT, **LIBRARY)
    assert shelf.only().url == OUT and shelf.only().agreed == frozenset()  # what was allowed was for the old address


def test_a_test_is_written_down_and_a_settled_call_is_sent_again(shelf: Shelf) -> None:
    one, store = shelf.add(), shelf.engine.store
    assert shelf.post(f"/{one.id}/test").headers["location"].endswith("m=tested")
    (call,) = store.deliveries(one.id)
    page = shelf.client.get(f"{PAGE}/{one.id}?fragment=1").text
    assert "webhook.test" in page and "On its way" in page and "Send again" not in page
    assert "m=" not in shelf.post(f"/{one.id}/again", delivery=str(call.id)).headers["location"]  # it still waits
    store.turn(one.id, False)
    store.turn(one.id, True)
    assert store.deliveries(one.id)[0].state == "dropped"
    assert "Given up: the webhook was paused." in shelf.client.get(f"{PAGE}/{one.id}").text
    other = shelf.add("Other")
    assert "m=" not in shelf.post(f"/{other.id}/again", delivery=str(call.id)).headers["location"]  # not its own
    assert shelf.post(f"/{one.id}/again", delivery=str(call.id)).headers["location"].endswith("m=again")
    assert store.deliveries(one.id)[0].state == "waiting"
    for odd in ("", "x", "-1", "9" * 40, "²"):
        assert "m=" not in shelf.post(f"/{one.id}/again", delivery=odd).headers["location"], odd


def test_a_long_list_is_read_by_pages(shelf: Shelf) -> None:
    one = shelf.add()
    for _ in range(hooks.SHOWN + 3):
        shelf.engine.test(one.id)
    page = shelf.client.get(f"{PAGE}/{one.id}").text
    assert page.count("On its way") == hooks.SHOWN
    older = re.search(r"\?before=(\d+)", page)
    assert older is not None
    rest = shelf.client.get(f"{PAGE}/{one.id}?before={older[1]}").text
    assert rest.count("On its way") == 3 and f"?fragment=1&amp;before={older[1]}" in rest
    assert shelf.client.get(f"{PAGE}/{one.id}?before=x").status_code == 200


def test_paused_resumed_renewed_deleted(shelf: Shelf) -> None:
    one = shelf.add()
    shelf.client.get(f"{PAGE}/{one.id}")
    shelf.post(f"/{one.id}/pause")
    page = shelf.client.get(f"{PAGE}/{one.id}").text
    assert not shelf.only().enabled and "Resume" in page and "Send a test" not in page
    assert "m=" not in shelf.post(f"/{one.id}/test").headers["location"]
    shelf.post(f"/{one.id}/resume")
    assert shelf.only().enabled
    shelf.post(f"/{one.id}/secret")
    renewed = shelf.only().secret
    page = shelf.client.get(f"{PAGE}/{one.id}").text
    assert renewed != one.secret and renewed in page and "24 hours" in page and one.secret not in page
    assert renewed not in shelf.client.get(f"{PAGE}/{one.id}").text
    assert shelf.post(f"/{one.id}/delete").headers["location"] == f"{PAGE}?m=deleted"
    assert shelf.engine.store.destinations() == []
    assert shelf.client.get(f"{PAGE}/{one.id}").headers["location"] == PAGE
    assert shelf.client.get(f"{PAGE}/wh_nothing/edit").headers["location"] == PAGE


def test_nothing_is_done_without_the_token_of_the_form_or_a_session(shelf: Shelf) -> None:
    one = shelf.add()
    stranger = TestClient(shelf.app, client=("127.0.0.1", 50001), follow_redirects=False)
    for what in ("test", "pause", "secret", "delete", "edit", "allow"):
        assert shelf.client.post(f"{PAGE}/{one.id}/{what}", data={}).status_code in (400, 403), what
        assert stranger.post(f"{PAGE}/{one.id}/{what}", data={}).headers["location"] == "/admin/login", what
    for path in ("", "/new", f"/{one.id}", f"/{one.id}/edit"):
        assert stranger.get(PAGE + path).headers["location"].startswith("/admin/login"), path
    assert shelf.only() == one and shelf.engine.store.deliveries(one.id) == []


def test_the_overview_says_which_one_waits_for_somebody(shelf: Shelf) -> None:
    one = shelf.add("Living room")

    def items() -> list[attention.Item]:
        found = attention.collect(shelf.app.state.runtime, [], False)
        return [item for item in found if (item.href or "").startswith(PAGE)]

    assert items() == []
    shelf.engine.store.turn(one.id, False)
    assert items() == []  # paused by hand: nobody waits for it
    shelf.engine.store.turn(one.id, True)
    with shelf.engine.store._write() as db:
        db.execute("UPDATE destinations SET enabled = 0, off_because = 'failing'")
    (item,) = items()
    assert item.href == f"{PAGE}/{one.id}" and "Living room" in shelf.client.get("/admin/").text
    assert "nothing got through for five days" in shelf.client.get(PAGE).text


def _fail(shelf: Shelf, one: Destination, why: str = "status", code: int | None = 503, ago: float = 0.0) -> None:
    """A call to it that is not taken; the failures began `ago` seconds ago."""
    shelf.engine.store.record("library.added", time.time(), "{}")
    found, now = shelf.engine.store.next_for(one.id, time.time() + 1), shelf.only()
    assert found is not None
    shelf.engine._settle(now, found[0], _Answer(code, why), 12)
    with shelf.engine.store._write() as db:
        db.execute("UPDATE destinations SET failing_since = failing_since - ?", (ago,))


def test_a_failure_that_lasts_is_on_the_home_page_with_its_reason(shelf: Shelf) -> None:
    one = shelf.add("Living room")
    _fail(shelf, one)
    page = _said(shelf.client.get(f"{PAGE}/{one.id}").text)
    assert "It has a problem of its own: error 503." in page and "Try 1 of 7" in page and "Try now" in page
    assert "is failing" not in shelf.client.get("/admin/").text  # a receiver that restarts is nobody's business
    _fail(shelf, one, "refused", None, ago=2 * hook_health.LASTING)
    home = _said(shelf.client.get("/admin/").text)
    assert "The webhook Living room is failing" in home and "the connection was refused" in home
    listed = shelf.client.get(PAGE).text
    assert "Nothing gets through since" in listed and listed.count('<i class="wait">') == 2
    call = shelf.engine.store.deliveries(one.id)[0]
    assert shelf.post(f"/{one.id}/again", delivery=str(call.id)).headers["location"].endswith("m=again")
    assert shelf.engine.store.next_time(one.id) == 0 and shelf.only().resume_at == 0


def test_one_that_was_turned_off_says_why_and_comes_back_with_a_test(shelf: Shelf) -> None:
    one = shelf.add("Living room")
    _fail(shelf, one, "tls_expired", None, ago=webhooks.GIVE_UP + 1)
    with shelf.engine.store._write() as db:
        db.execute("UPDATE destinations SET failures = ?", (webhooks.ENOUGH,))
    _fail(shelf, one, "tls_expired", None)
    assert shelf.only().off_because == "failing"
    page = _said(shelf.client.get(f"{PAGE}/{one.id}").text)
    assert "nothing got through for five days. Its certificate has expired. Since" in page and "Turn it back on" in page
    assert shelf.post(f"/{one.id}/resume").headers["location"].endswith("m=tried")
    sent = shelf.engine.store.deliveries(one.id)
    assert [d.type for d in sent if d.state == "waiting"] == ["webhook.test"] and shelf.only().enabled


def test_the_old_address_of_the_settings_becomes_one_of_them(tmp_path: Path) -> None:
    shelf = Shelf(tmp_path, f'webhook = "{HOME}"\n')
    one = shelf.only()
    assert (one.name, one.url, one.types) == ("Webhook", HOME, frozenset(FAMILIES["library"]))
    assert one.agreed == frozenset() and one.enabled  # nobody allowed its address yet: the page asks
    assert "webhook" not in shelf.config.read_text() and UID in shelf.config.read_text()
    assert 'name="agree" value="192.168.1.20"' in shelf.client.get(f"{PAGE}/{one.id}").text
    shelf.engine.close()


@pytest.mark.parametrize("old", ['""', "3", '"not an address"'])
def test_an_old_address_that_is_none_only_leaves_the_settings(tmp_path: Path, old: str) -> None:
    shelf = Shelf(tmp_path, f"webhook = {old}\n")
    assert shelf.engine.store.destinations() == [] and "webhook" not in shelf.config.read_text()
    shelf.engine.close()


def test_the_pages_say_it_when_the_store_cannot_be_used(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(type(shelf.engine.store), "usable", property(lambda _: False))
    page = shelf.client.get(PAGE)
    assert page.status_code == 503 and "the log of the bridge says why" in page.text and f"{PAGE}/new" not in page.text
    assert shelf.client.get(f"{PAGE}/wh_x").headers["location"] == PAGE
    assert shelf.post(name="Script", url=OUT, **LIBRARY).status_code == 400
    assert shelf.client.get("/admin/config").status_code == shelf.client.get("/admin/").status_code == 200


def test_every_text_has_its_french() -> None:
    said = {*hooks.FAMILY_NAMES.values(), *hooks.EVENT_NAMES.values(), *hooks.WHY.values(), *hooks.SAID.values()}
    said |= {*hooks.CODES.values(), *hooks.OFF_FOR.values(), *OFF.values(), hooks._BROKEN}
    assert set(hooks.OFF_FOR) == set(OFF)
    said |= {text for _, text in hooks.FAULTS.values()} | {hooks._ANSWERED, hooks._PAUSED, hooks._UNREADABLE}
    assert set(hooks.EVENT_NAMES) == {*TYPES, "webhook.test"} and set(hooks.FAMILY_NAMES) == set(FAMILIES)
    assert sorted(said - set(FR)) == []
