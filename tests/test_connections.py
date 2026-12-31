# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the bridge is connected to: how each connection is held, judged and tried, and the recipes to paste."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from lantern_bridge import health, service_status
from lantern_bridge.admin import connections_page, recipes, signin, words
from lantern_bridge.admin.i18n import FR, translator
from lantern_bridge.api.rights import BRIDGE_RIGHTS
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, load, parse_text
from lantern_bridge.connections import DOWN, METRICS, MQTT, NAMES, NTFY, SIGNIN, UP, Connections
from test_admin import _admin, _csrf
from test_webhooks_page import UID

ISSUER = "https://sign.example.org"
PAGE = "/admin/connections"


class Bridge:
    def __init__(self, tmp_path: Path, more: str = "") -> None:
        state = tmp_path / "state"
        state.mkdir()
        (state / "config.toml").write_text(
            f'uid = "{UID}"\nname = "Shelf"\nannounce = false\natlas = false\nupdate_check = false\n{more}'
        )
        self.app = make_app(load(state / "config.toml"), state, config_path=state / "config.toml", run=False)
        self.client = _admin(TestClient(self.app, client=("127.0.0.1", 50000), follow_redirects=False))
        self.csrf = _csrf(self.client.get("/admin/config").text)

    @property
    def runtime(self) -> Any:
        return self.app.state.runtime

    def page(self) -> str:
        return str(self.client.get(PAGE).text)

    def attempt(self, key: str) -> Any:
        return self.client.post(f"{PAGE}/{key}/test", data={"csrf": self.csrf})

    def kinds(self) -> list[tuple[str, str]]:
        return [(one.kind, one.subject) for one in self.runtime.history.events() if one.kind.startswith("connection_")]


@pytest.fixture
def bridge(tmp_path: Path) -> Iterator[Bridge]:
    one = Bridge(tmp_path, 'notify = "https://ntfy.example.org/very-secret-topic"\nmetrics = true\n')
    yield one
    one.app.state.webhooks.close()


def _row(page: str, key: str) -> str:
    return page.split(f'<li id="link-{key}"', 1)[1].split("</li>", 1)[0]


# -- how each is held -------------------------------------------------------------------------------------------------


def test_only_a_turn_is_told_and_the_moment_it_began_is_kept() -> None:
    clock, told = [100.0], []
    links = Connections(clock=lambda: clock[0])
    links.tell = lambda kind, subject, detail: told.append((kind, subject, detail))
    links.note(MQTT, "nobody asked")
    assert links.of(MQTT) is None and links.error(MQTT) is None  # off: nothing is noted of it
    links.aim({MQTT: "broker", NTFY: None})
    links.note(MQTT, None)
    assert told == []  # the first exchange is no news
    for clock[0], error in ((110.0, "It is off."), (120.0, "It refuses."), (130.0, None), (140.0, None)):
        links.note(MQTT, error)
        if clock[0] == 120.0:
            held = links.of(MQTT)
            assert held is not None and (held.at, held.since, held.error) == (100.0, 110.0, "It refuses.")
    assert told == [(DOWN, "MQTT", "It is off."), (UP, "MQTT", "")]
    held = links.of(MQTT)
    assert held is not None and (held.at, held.since, held.error) == (140.0, None, None)


def test_another_address_starts_from_nothing_and_the_same_one_goes_on() -> None:
    links = Connections()
    links.aim({MQTT: "one", METRICS: "on"})
    links.note(MQTT, "It is off.")
    links.note(METRICS, None)
    links.aim({MQTT: "one", METRICS: "on"})
    assert links.error(MQTT) == "It is off."
    links.aim({MQTT: "two", METRICS: None})
    assert links.error(MQTT) is None and links.of(METRICS) is None
    held = links.of(MQTT)
    assert held is not None and held.at is None and "two" not in held.aim  # an address may hold a secret


def test_a_reload_of_the_settings_forgets_nothing(tmp_path: Path) -> None:
    config = Config(uid=UID, name="Shelf", announce=False, notify="https://ntfy.example.org/shelf", metrics=True)
    path = tmp_path / "state" / "config.toml"
    path.parent.mkdir()
    path.write_text(config.to_toml())
    app: Any = make_app(load(path), path.parent, config_path=path, run=False)
    before = app.state.runtime.connections
    before.note(NTFY, "ConnectError")
    client = _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False))
    page = client.get("/admin/config/general").text
    said = client.post("/admin/config/general", data={"csrf": _csrf(page), "name": "Another"})
    assert said.status_code == 303 and app.state.runtime.config.name == "Another"
    assert app.state.runtime.connections is before and before.error(NTFY) == "ConnectError"


# -- the same state everywhere ----------------------------------------------------------------------------------------


def test_health_the_page_and_the_journal_say_the_same(bridge: Bridge) -> None:
    assert "nothing yet" in _row(bridge.page(), NTFY)
    bridge.runtime.connections.note(NTFY, "ConnectError")
    assert {c.name: c.status for c in health.run(bridge.runtime)}["alerts"] == health.WARN
    assert {s.key: s.state for s in service_status.services(bridge.runtime)}["alerts"] == "part"
    row = _row(bridge.page(), NTFY)
    assert "to check" in row and "This address does not answer." in row and "Check the address" in row
    assert "1 to check" in bridge.client.get("/admin/config").text
    bridge.runtime.connections.note(NTFY, None)
    assert {c.name: c.status for c in health.run(bridge.runtime)}["alerts"] == health.OK
    assert "works" in _row(bridge.page(), NTFY)
    assert sorted(bridge.kinds()) == [(DOWN, "ntfy"), (UP, "ntfy")]


def test_the_page_keeps_secrets_and_says_what_could_be_connected(bridge: Bridge) -> None:
    page = bridge.page()
    assert "ntfy.example.org" in page and "very-secret-topic" not in page
    off = page.split('class="unlinked"', 1)[1]
    for name in ("Home Assistant (MQTT)", "Webhooks", "E-mail", "Sign-in with your usual account", "Web sites"):
        assert name in off, name
    assert 'id="link-mqtt"' not in page
    fragment = bridge.client.get(f"{PAGE}?fragment=list").text
    assert "<html" not in fragment and 'id="link-ntfy"' in fragment


def test_prometheus_is_connected_once_it_has_read(bridge: Bridge) -> None:
    assert "nothing yet" in _row(bridge.page(), METRICS)
    assert bridge.client.get("/metrics").status_code == 200
    assert "works" in _row(bridge.page(), METRICS) and "last exchange" in _row(bridge.page(), METRICS)


def test_a_trial_says_what_came_of_it(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    notifier = bridge.runtime.notifier
    monkeypatch.setattr(notifier, "test", lambda: setattr(notifier, "error", "ConnectError"))
    said = bridge.attempt(NTFY)
    assert said.status_code == 502 and "The trial did not go through" in said.text and "ConnectError" not in said.text
    monkeypatch.setattr(notifier, "test", lambda: setattr(notifier, "error", None))
    said = bridge.attempt(NTFY)
    assert said.status_code == 303 and bridge.client.get(said.headers["location"]).status_code == 200
    assert bridge.attempt(MQTT).headers["location"] == PAGE  # off: nothing to try
    assert bridge.client.post(f"{PAGE}/{NTFY}/test", data={"csrf": "no"}).status_code == 403
    codes = [bridge.attempt(NTFY).status_code for _ in range(40)]
    assert 429 in codes


def test_a_webhook_that_fails_is_on_the_page(bridge: Bridge) -> None:
    store = bridge.app.state.webhooks.store
    one = store.add("Script", "https://hooks.example.org/x", ("library.added",))
    assert "1 webhook" in _row(bridge.page(), "webhooks")
    store.turn(one.id, False, "failing")
    assert "to check" in _row(bridge.page(), "webhooks")


def test_every_text_has_its_french() -> None:
    texts = {text for text in NAMES.values() if text in FR} | set(connections_page.TRIED.values())
    source = Path(connections_page.__file__).read_text(encoding="utf-8")
    texts |= set(re.findall(r'^ +"([A-Z][^"]+ [^"]+)",$', source, re.MULTILINE))
    for one in recipes.made(Config(uid=UID), "https://games.example.org"):
        texts |= {one.what, *one.steps, *(need.text for need in one.needs), *((one.more[0],) if one.more else ())}
    texts |= {"Connection lost", "Connection back"}
    assert len(texts) > 25 and sorted(texts - set(FR)) == []
    for error in ("ConnectError", "ReadTimeout", "401", "503", "the provider's configuration could not be read: X"):
        assert words.why(error, translator("fr")), error


# -- the provider of the sign-in --------------------------------------------------------------------------------------


def _provider(answer: Any, noted: Any) -> signin.OidcSignIn:
    config = parse_text(
        f'uid = "{UID}"\n[sign_in.oidc]\nenabled = true\nissuer = "{ISSUER}"\nclient_id = "x"\npublic_url = "https://games.example.org"\n'
        '[sign_in.roles]\nteam = "owner"\n'
    )
    assert config.sign_in is not None and config.sign_in.oidc is not None
    client = httpx.Client(transport=httpx.MockTransport(answer))
    return signin.OidcSignIn(config.sign_in.oidc, None, client, noted=noted)


def test_the_provider_is_asked_before_somebody_needs_it() -> None:
    links, up, asked = Connections(), [False], []
    links.aim({SIGNIN: ISSUER})

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        found = {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/a", "token_endpoint": f"{ISSUER}/t"}
        return httpx.Response(200, json=found) if up[0] else httpx.Response(503)

    provider = _provider(answer, lambda error: links.note(SIGNIN, error))
    assert provider.look() and links.error(SIGNIN)
    up[0] = True
    assert provider.look() is None and links.error(SIGNIN) is None
    before = len(asked)
    provider.watch()
    provider.watch()  # too soon: not asked again
    until = time.monotonic() + 5
    while len(asked) == before and time.monotonic() < until:
        time.sleep(0.01)
    time.sleep(0.05)
    assert len(asked) == before + 1


# -- the recipes ------------------------------------------------------------------------------------------------------


def test_the_recipes_hold_the_address_and_no_secret(bridge: Bridge) -> None:
    here = {"host": "192.0.2.7:8080"}
    page = bridge.client.get(f"{PAGE}/recipes", headers=here).text
    assert "http://192.0.2.7:8080/healthz" in page and recipes.STAND_IN not in page
    assert "very-secret-topic" not in page and page.count('<details name="recipe"') == 8
    alone = bridge.client.get(f"{PAGE}/recipes", headers={"host": "localhost:8080"}).text
    assert recipes.STAND_IN in alone and "only works on this very machine" in alone
    for one in recipes.made(bridge.runtime.config, "https://games.example.org"):
        assert re.fullmatch(r"\d+\.\d+\.\d+", one.tried), one.key
        assert all("%(" not in paste.text for paste in one.pastes), one.key


def test_a_recipe_says_what_it_needs(bridge: Bridge) -> None:
    met = {
        one.key: [need.met for need in one.needs]
        for one in recipes.made(bridge.runtime.config, "https://games.example.org")
    }
    assert met["home-assistant"] == [False] and met["grafana"] == [True] and met["homepage"][-1] is None
    prometheus = recipes.made(bridge.runtime.config, "https://games.example.org")[1].pastes[0].text
    assert "scheme: https" in prometheus and '"games.example.org:443"' in prometheus


def test_a_recipe_that_acts_names_the_rights_of_its_token(bridge: Bridge) -> None:
    made = {one.key: one for one in recipes.made(bridge.runtime.config, "https://games.example.org")}
    assert made["home-assistant-actions"].rights == ("sources.scan", "requests.read", "requests.answer")
    assert made["n8n"].rights == ("requests.read", "requests.answer")
    assert made["romm"].rights == ("sources.scan",)
    for one in made.values():
        assert set(one.rights) <= set(BRIDGE_RIGHTS), one.key
    page = bridge.client.get(f"{PAGE}/recipes").text
    assert '<code translate="no">requests.answer</code>' in page


def test_the_workflow_of_n8n_is_one_n8n_reads(bridge: Bridge) -> None:
    made = {one.key: one for one in recipes.made(bridge.runtime.config, "https://games.example.org")}
    workflow = json.loads(made["n8n"].pastes[0].text)
    names = {node["name"] for node in workflow["nodes"]}
    links = [link["node"] for out in workflow["connections"].values() for branch in out["main"] for link in branch]
    assert set(workflow["connections"]) | set(links) == names
    for node in workflow["nodes"]:
        for value in node["parameters"].values():
            if isinstance(value, str) and value.startswith("={{"):
                assert "}}" not in value[3:-2], node["name"]  # n8n would end the expression there


def test_the_dashboard_reads_what_the_bridge_measures(bridge: Bridge) -> None:
    said = bridge.client.get(recipes.DASHBOARD)
    assert said.status_code == 200
    board = json.loads(said.text)
    asked = set(re.findall(r"lantern_bridge_[a-z_]+", json.dumps(board["panels"])))
    measured = bridge.client.get("/metrics").text
    known = set(re.findall(r"^# TYPE (\S+)", measured, re.MULTILINE))
    given = known | {f"{one}{end}" for one in known for end in ("_bucket", "_sum", "_count")}
    assert len(asked) > 8 and asked - given == set()


def test_a_down_link_never_blocks_the_page(bridge: Bridge) -> None:
    bridge.runtime.publisher = SimpleNamespace(connected=False)
    assert bridge.client.get(PAGE).status_code == 200
    bridge.runtime.publisher = None
