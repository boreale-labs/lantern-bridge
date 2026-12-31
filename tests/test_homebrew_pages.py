# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the homebrew sources and their routes in the API, over a made-up source."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from homebrew_host import HOUSE, PNG, SOURCE, Host, nro
from lantern_bridge import health
from lantern_bridge.api import BASE
from lantern_bridge.api.rights import BRIDGE_RIGHTS
from lantern_bridge.config import BIVOUAC, ApiPlan, HomebrewSource, load
from lantern_bridge.homebrew_sources import HomebrewSources
from lantern_bridge.open_source import Fetcher, folder_name
from test_account_pages import _bridge
from test_admin import _admin, _client, _csrf
from test_api_reading import _bearer
from test_api_reading import _client as _outside

KEY = folder_name(SOURCE)
HOME = "/admin/homebrew"
SHELF = f"{HOME}/source/{KEY}"
BRICK = {"kind": "brick", "what": "It can damage the storage", "protect": "Back it up first"}
CRASH = {"kind": "crash", "what": "Some games stop"}


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Host:
    """The internet of these tests: one source, and the files of its authors. A bridge that starts again after a
    change of its settings finds it too."""
    host = Host()
    host.app("lamp", level="ridge", owner={"login": "moss-lab"}, pictures={"icon": {"file": "p/lamp.png"}})
    host.app("clock", level="summit", risks=[BRICK], owner={"login": "moss-lab"})
    host.app("wind", level="trail", risks=[CRASH], links={"needs": [{"id": "lamp"}]})
    host.app("old", upkeep={"state": "unmaintained"}, links={"replacements": [{"id": "lamp"}]})
    host.app("bag", install=None)
    host.pages["https://homebrew.example.org/p/lamp.png"] = PNG
    host.publish()
    made = host.fetcher()

    def init(self: Fetcher, **_: Any) -> None:
        self.__dict__.update(made.__dict__)

    monkeypatch.setattr(Fetcher, "__init__", init)
    monkeypatch.setattr(Fetcher, "close", lambda self: None)
    monkeypatch.setattr("lantern_bridge.admin.homebrew_page.PATIENCE", 0.0)
    return host


def _service(client: TestClient) -> HomebrewSources:
    service = client.app.state.runtime.homebrew_sources  # type: ignore[attr-defined]
    assert isinstance(service, HomebrewSources)
    return service


def _kept(client: TestClient) -> list[HomebrewSource]:
    """The sources of the settings, as they are written."""
    return load(client.app.state.runtime.state_dir / "config.toml").homebrew_sources  # type: ignore[attr-defined]


def _post(client: TestClient, path: str, **fields: str) -> Any:
    return client.post(path, data={"csrf": _csrf(client.get(HOME).text), **fields})


@pytest.fixture
def client(tmp_path: Path, host: Host) -> TestClient:
    """A bridge that has the source, read once."""
    client = _admin(_client(tmp_path))
    assert _post(client, f"{HOME}/sources/add", url=SOURCE).headers["location"].endswith("?m=homebrew_source_added")
    _service(client).pass_()
    return client


# -- the sources ---------------------------------------------------------------------------------------


def test_bivouac_is_there_first_and_nothing_is_offered(tmp_path: Path, host: Host) -> None:
    client = _admin(_client(tmp_path))
    page = client.get(HOME).text
    assert "Bivouac" in page and "by default" in page
    assert f"/admin/homebrew/sources/{folder_name(BIVOUAC)}/remove" not in page
    refused = _post(client, f"{HOME}/sources/{folder_name(BIVOUAC)}/remove")
    assert refused.status_code == 400
    assert not _service(client).library.homebrew(())


def test_a_source_is_read_and_its_host_said_before_it_is_added(tmp_path: Path, host: Host) -> None:
    client = _admin(_client(tmp_path))
    shown = _post(client, f"{HOME}/sources/read", url=SOURCE)
    assert shown.status_code == 200
    assert "Example source" in shown.text and "<strong>homebrew.example.org</strong>" in shown.text
    assert "whoever publishes it answers for what is in it" in shown.text
    assert len(_kept(client)) == 1
    assert _post(client, f"{HOME}/sources/add", url=SOURCE).status_code == 303
    urls = [one.url for one in _kept(client)]
    assert urls == [BIVOUAC, SOURCE]
    assert "This source is already there." in _post(client, f"{HOME}/sources/read", url=SOURCE).text
    assert _post(client, f"{HOME}/sources/add", url=SOURCE).status_code == 400


@pytest.mark.parametrize("url", ["", "http://homebrew.example.org/source.json", "file:///etc/passwd", "https://"])
def test_an_address_that_is_none_is_refused(tmp_path: Path, host: Host, url: str) -> None:
    client = _admin(_client(tmp_path))
    assert _post(client, f"{HOME}/sources/read", url=url).status_code == 400
    assert _post(client, f"{HOME}/sources/add", url=url).status_code == 400
    assert not host.asked


def test_a_machine_of_the_house_is_read_only_when_somebody_says_so(tmp_path: Path, host: Host) -> None:
    host.places["homebrew.example.org"] = [HOUSE]
    client = _admin(_client(tmp_path))
    refused = _post(client, f"{HOME}/sources/read", url=SOURCE)
    assert refused.status_code == 400 and 'name="local"' in refused.text and not host.asked
    shown = _post(client, f"{HOME}/sources/read", url=SOURCE, local="on")
    assert shown.status_code == 200 and 'name="local" value="on"' in shown.text
    _post(client, f"{HOME}/sources/add", url=SOURCE, local="on")
    assert _kept(client)[1].local


def test_what_a_source_says_of_itself_is_text(tmp_path: Path, host: Host) -> None:
    host.name = "<script>alert(1)</script>"
    host.publish()
    shown = _post(_admin(_client(tmp_path)), f"{HOME}/sources/read", url=SOURCE).text
    assert "<script>alert" not in shown


def test_the_settings_of_a_source_are_kept_and_bounded(client: TestClient) -> None:
    done = _post(client, f"{HOME}/sources/{KEY}/settings", mode="all", level="ridge", consoles="switch", risky="on")
    assert done.status_code == 303
    kept = _kept(client)[1]
    assert kept == HomebrewSource(SOURCE, mode="all", level="ridge", risky=True, consoles=("switch",))
    assert _post(client, f"{HOME}/sources/{KEY}/settings", mode="never").status_code == 400
    assert _post(client, f"{HOME}/sources/{'0' * 16}/settings", mode="all").status_code == 400


def test_a_source_turned_off_offers_nothing_and_keeps_the_choices(client: TestClient) -> None:
    _post(client, f"{SHELF}/lamp", offer="1")
    _service(client).pass_()
    assert _service(client).library.homebrew(())
    _post(client, f"{HOME}/sources/{KEY}/switch", on="0")
    assert not _service(client).library.homebrew(())
    assert client.get(SHELF).headers["location"] == HOME
    _post(client, f"{HOME}/sources/{KEY}/switch", on="1")
    _service(client).pass_()
    assert [e.name for e in _service(client).library.homebrew(())] == ["Lamp"]


def test_a_source_removed_takes_its_choices_with_it(client: TestClient) -> None:
    _post(client, f"{SHELF}/lamp", offer="1")
    assert _post(client, f"{HOME}/sources/{KEY}/remove").headers["location"].endswith("homebrew_source_removed")
    assert not _service(client).choices.chosen(SOURCE)
    assert KEY not in _service(client).shelves


def test_a_source_that_moved_is_followed_only_when_asked(client: TestClient, host: Host) -> None:
    there = "https://new.example.org/source.json"
    host.more["moved"] = there
    host.publish()
    _post(client, f"{SHELF}/lamp", offer="1")
    _service(client).recheck(KEY)
    _service(client).pass_()
    page = client.get(HOME).text
    assert there in page and SOURCE in [one.url for one in _kept(client)]
    assert _post(client, f"{HOME}/sources/{KEY}/move", to="https://other.example.org/source.json").status_code == 400
    assert _post(client, f"{HOME}/sources/{KEY}/move", to=there).status_code == 303
    assert "lamp" in _service(client).choices.chosen(there)


# -- its homebrew --------------------------------------------------------------------------------------


def test_the_catalogue_is_the_best_first_and_says_the_risks(client: TestClient) -> None:
    page = client.get(SHELF).text
    names = re.findall(r"<strong>(\w+)</strong>", page.split('id="results"')[1])
    assert names[0] == "Clock" and set(names) == {"Lamp", "Clock", "Wind", "Old", "Bag"}
    assert "Brick risk" in page and "Crash risk" in page and "no longer maintained" in page and "Ridge" in page
    assert client.get(f"{SHELF}?q=moss-lab").text.count('class="game') == 2
    assert client.get(f"{SHELF}?kind=risk").text.count('class="game') == 2


def test_a_homebrew_says_its_risks_first_then_what_it_needs(client: TestClient) -> None:
    page = client.get(f"{SHELF}/clock").text
    assert page.index("It can damage the storage") < page.index("Offer it all the same")
    assert "Back it up first" in page
    assert "Lamp" in client.get(f"{SHELF}/wind").text.split("What it needs")[1].split("</section>")[0]
    old = client.get(f"{SHELF}/old").text
    assert "Its author no longer maintains it" in old and "To use instead:" in old
    assert "It is installed by hand" in client.get(f"{SHELF}/bag").text
    assert client.get(f"{SHELF}/nothing").headers["location"] == SHELF


def test_a_grave_risk_is_offered_only_once_it_was_read(client: TestClient) -> None:
    refused = _post(client, f"{SHELF}/clock", offer="1")
    assert refused.status_code == 400 and "Read its risks" in refused.text
    assert _post(client, f"{SHELF}/clock", offer="1", read="security").status_code == 400
    assert not _service(client).choices.chosen(SOURCE)
    assert _post(client, f"{SHELF}/clock", offer="1", read="brick").status_code == 303
    _service(client).pass_()
    entry = _service(client).library.homebrew(())[0]
    assert entry.name == "Clock" and (entry.description or "").startswith("KNOWN RISKS")


def test_a_risk_known_later_withdraws_it_and_asks_the_administrator(client: TestClient, host: Host) -> None:
    _post(client, f"{SHELF}/lamp", offer="1")
    _service(client).pass_()
    host.sheets["lamp"]["risks"] = [BRICK]
    host.publish()
    _service(client).recheck(KEY)
    _service(client).pass_()
    assert not _service(client).library.homebrew(())
    page = client.get(HOME).text
    assert "a serious risk is now known" in page and f"{SHELF}/lamp" in page
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    assert "homebrew-risks" in {check.name for check in health.run(runtime)}
    assert "a serious risk is now known" in client.get("/admin").text.lower()
    assert "homebrew_held" in {event.kind for event in runtime.history.events(50)}
    assert "Withdrawn from the consoles" in client.get(f"{SHELF}/lamp").text
    _post(client, f"{SHELF}/lamp", offer="0")
    assert "homebrew-risks" not in {check.name for check in health.run(runtime)}


def test_the_choice_is_undone_and_both_are_in_the_journal(client: TestClient) -> None:
    _post(client, f"{SHELF}/lamp", offer="1")
    _service(client).pass_()
    assert "Offered to the consoles" in client.get(f"{SHELF}/lamp").text
    assert _post(client, f"{SHELF}/lamp", offer="0").status_code == 303
    assert not _service(client).library.homebrew(())
    kinds = [event.kind for event in client.app.state.runtime.history.events(50)]  # type: ignore[attr-defined]
    assert "homebrew_chosen" in kinds and "homebrew_left_out" in kinds


def test_an_icon_comes_from_here_and_only_an_image(client: TestClient, host: Host) -> None:
    icon = client.get(f"{SHELF}/lamp/icon")
    assert icon.status_code == 200 and icon.headers["content-type"] == "image/png" and icon.content == PNG
    assert icon.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"{SHELF}/clock/icon").status_code == 404
    assert client.get(f"{SHELF}/lamp/shot/0").status_code == 404
    assert client.get(f"{SHELF}/lamp/shot/-1").status_code == 404
    assert "homebrew.example.org/p/" not in client.get(SHELF).text


def test_a_page_that_names_no_link_of_script(client: TestClient, host: Host) -> None:
    host.app("bad", name="<img src=x>", risks=[{"kind": "crash", "what": "<b>x</b>", "source": "javascript:alert(1)"}])
    host.publish()
    _service(client).recheck(KEY)
    _service(client).pass_()
    page = client.get(f"{SHELF}/bad").text
    assert "javascript:" not in page and "<img src=x" not in page and "<b>x</b>" not in page


def test_nobody_reads_or_changes_them_signed_out_or_without_the_token(client: TestClient) -> None:
    assert client.post(f"{SHELF}/lamp", data={"offer": "1"}).status_code == 403
    assert not _service(client).choices.chosen(SOURCE)
    client.cookies.clear()
    for path in (SHELF, f"{SHELF}/lamp", f"{SHELF}/lamp/icon"):
        assert "/admin/login" in client.get(path).headers["location"]


# -- the API -------------------------------------------------------------------------------------------


@pytest.fixture
def api(tmp_path: Path, host: Host) -> Any:

    sources = [HomebrewSource(BIVOUAC, enabled=False), HomebrewSource(SOURCE)]
    app = _bridge(tmp_path, homebrew_sources=sources, api=ApiPlan(True))
    app.state.runtime.homebrew_sources.pass_()
    return app


def _ask(app: Any, method: str, path: str, body: Any = None, status: int = 200) -> Any:

    answer = _outside(app).request(
        method, BASE + path, headers=_bearer(app, *BRIDGE_RIGHTS), **({"json": body} if body is not None else {})
    )
    assert answer.status_code == status, answer.text
    return answer.json()


def test_the_api_lists_the_sources_and_their_homebrew(api: Any) -> None:
    items = _ask(api, "GET", "/library/homebrew/sources")["items"]
    assert [(one["name"], one["enabled"], one["homebrew"]) for one in items][1] == ("Example source", True, 5)
    rows = _ask(api, "GET", f"/library/homebrew/sources/{KEY}/homebrew")["items"]
    clock = next(row for row in rows if row["id"] == "clock")
    assert clock["risk"] == "brick" and clock["level"] == "summit" and clock["state"] == "none"
    assert clock["homebrew"] == "org.example.homebrew.clock" and clock["consoles"] == ["switch1"]
    _ask(api, "GET", f"/library/homebrew/sources/{folder_name(BIVOUAC)}/homebrew", status=404)
    _ask(api, "GET", "/library/homebrew/sources/nothing/homebrew", status=400)


def test_the_api_offers_a_homebrew_and_names_the_risks_to_accept(api: Any) -> None:
    where = f"/library/homebrew/sources/{KEY}/homebrew"
    assert "brick" in _ask(api, "PUT", f"{where}/clock", {}, 409)["detail"]
    assert _ask(api, "PUT", f"{where}/clock", {"accept": ["brick"]})["state"] == "coming"
    api.state.runtime.homebrew_sources.pass_()
    assert _ask(api, "PUT", f"{where}/clock", {"accept": ["brick"]})["state"] == "offered"
    assert _ask(api, "DELETE", f"{where}/clock")["state"] == "none"
    assert not api.state.runtime.homebrew_sources.library.homebrew(())
    _ask(api, "PUT", f"{where}/nobody", {}, 404)
    _ask(api, "PUT", f"{where}/clock", {"accept": ["crash"]}, 400)


def test_going_back_to_the_version_before_and_following_again(client: TestClient, host: Host) -> None:
    _post(client, f"{SHELF}/lamp", offer="1")
    _service(client).pass_()
    host.app("lamp", nro("lamp again"), version="2.0", date="2026-12-20")
    host.publish()
    _service(client).recheck()
    _service(client).pass_()
    page = client.get(f"{SHELF}/lamp").text
    assert "Go back to 1.0" in page
    shown = re.search(r'name="version" value="([^"]+)"', page)
    assert shown is not None
    assert "That changed" in _post(client, f"{SHELF}/lamp/back", version="other").text
    done = _post(client, f"{SHELF}/lamp/back", version=shown[1])
    assert done.headers["location"].endswith("lamp?m=homebrew_back")
    page = client.get(f"{SHELF}/lamp").text
    assert "Held on 1.0" in page and "Follow new versions again" in page
    assert [e.version for e in _service(client).library.homebrew(())] == ["1.0"]
    assert _post(client, f"{SHELF}/lamp/follow").headers["location"].endswith("lamp?m=homebrew_follow")
    assert [e.version for e in _service(client).library.homebrew(())] == ["2.0"]
    assert _post(client, f"{HOME}/back", repo="nobody/nothing", version="x").status_code == 409
    assert _post(client, f"{HOME}/follow", repo="nobody/nothing").status_code == 409


def test_a_homebrew_can_ask_before_an_update_and_is_approved_from_its_page(client: TestClient, host: Host) -> None:
    _post(client, f"{SHELF}/lamp", offer="1")
    _service(client).pass_()
    assert "Ask me first" in client.get(f"{SHELF}/lamp").text
    assert _post(client, f"{SHELF}/lamp/ask", on="1").headers["location"].endswith("lamp?m=homebrew_asks_set")
    host.app("lamp", nro("lamp again"), version="2.0", date="2026-12-20")
    host.publish()
    _service(client).recheck()
    _service(client).pass_()
    page = client.get(f"{SHELF}/lamp").text
    assert "2.0 waits for your approval." in page and "Approve 2.0" in page
    home = client.get(HOME).text
    assert "Waiting for your approval" in home
    shown = re.search(r'name="version" value="([^"]+)"', page)
    assert shown is not None
    assert "That changed" in _post(client, f"{SHELF}/lamp/approve", version="other").text
    done = _post(client, f"{SHELF}/lamp/approve", version=shown[1])
    assert done.headers["location"].endswith("lamp?m=homebrew_approve")
    assert [e.version for e in _service(client).library.homebrew(())] == ["2.0"]
