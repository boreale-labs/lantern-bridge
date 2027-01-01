from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.server import SqliteAccounts
from lantern.uid import new_uid

from lantern_bridge.admin.i18n import _BASE, CATALOGS
from lantern_bridge.app import make_app
from lantern_bridge.config import BackupPlan, Config, FolderSource

PASSWORD = "correct horse battery"


def _client(
    tmp_path: Path,
    *,
    lan_only: bool = True,
    host: str = "127.0.0.1",
    sources: bool = False,
    key: str = "",
    plain: bool = False,
) -> TestClient:
    state = tmp_path / "state"
    games = tmp_path / "games"
    games.mkdir(parents=True, exist_ok=True)
    config = Config(
        uid=new_uid(),
        name="Test shelf",
        admin_lan_only=lan_only,
        sources=[FolderSource("games", games)] if sources else [],
        backup=BackupPlan(key=key) if key else BackupPlan(),
        plain_http=plain,
    )
    return TestClient(make_app(config, state, run=False), client=(host, 50000), follow_redirects=False)


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf" value="([^"]+)"', html)
    assert match
    return match.group(1)


def _admin(client: TestClient) -> TestClient:
    """Create the administrator, who is then signed in."""
    code = client.app.state.admin.setup_code()  # type: ignore[attr-defined]
    made = client.post("/admin/setup", data={"code": code, "name": "boss", "password": PASSWORD})
    assert made.status_code == 303 and made.headers["location"] == "/admin/start"
    return client


def _colleague(client: Any, name: str, role: str = "admin", password: str = PASSWORD) -> None:
    """Somebody else who runs the bridge: an account, the role its owner gives it, and its password."""
    app: Any = getattr(client, "app", client)  # a browser of the bridge, or the bridge itself
    accounts = app.state.accounts
    user = accounts.user(name) or accounts.create_user(name, ())
    app.state.admin.people.give(user, (role,))
    assert app.state.admin.people.set_password(user, password, None) is None


def _as(client: TestClient, name: str, password: str = PASSWORD, host: str = "127.0.0.1") -> TestClient:
    """Another browser, signed in to the same bridge as this account."""
    other = TestClient(client.app, client=(host, 50001), follow_redirects=False)
    assert other.post("/admin/login", data={"name": name, "password": password}).status_code == 303
    return other


@pytest.fixture(autouse=True)
def _quiet() -> Iterator[None]:
    yield
    logging.getLogger("lantern_bridge").handlers.clear()


def test_the_pages_start_with_the_setup(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/admin/").headers["location"] == "/admin/setup"
    page = client.get("/admin/setup")
    assert page.status_code == 200
    assert "Create the administrator" in page.text


def test_the_setup_needs_its_code_and_a_long_password(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.post("/admin/setup", data={"code": "0000-0000", "name": "a", "password": PASSWORD}).status_code == 400
    code = client.app.state.admin.setup_code()  # type: ignore[attr-defined]
    assert client.post("/admin/setup", data={"code": code, "name": "a", "password": "short"}).status_code == 400
    assert not (tmp_path / "state" / "people.json").exists()


def test_the_setup_says_what_is_wrong_by_its_field_and_keeps_the_rest(tmp_path: Path) -> None:
    client = _client(tmp_path)
    code = client.app.state.admin.setup_code()  # type: ignore[attr-defined]
    wrong = client.post("/admin/setup", data={"code": "0000-0000", "name": "Sam", "password": PASSWORD}).text
    for refusal in ("That is not the setup code.", "An administrator exists already."):
        assert all(refusal in texts for code, texts in CATALOGS.items() if code not in _BASE), refusal
    assert 'aria-describedby="h-code e-code"' in wrong and 'value="Sam"' in wrong and PASSWORD not in wrong
    short = client.post("/admin/setup", data={"code": code, "name": "Sam", "password": "short"}).text
    assert 'id="e-password"' in short and f'value="{code}"' in short and "e-code" not in short
    for _ in range(8):  # only a wrong code is a guess
        assert client.post("/admin/setup", data={"code": code, "name": "Sam", "password": "short"}).status_code == 400
    typed = f" {code.lower().replace('-', ' ')} "  # as it is copied by hand
    assert client.post("/admin/setup", data={"code": typed, "name": "Sam", "password": PASSWORD}).status_code == 303
    assert client.get("/admin/").status_code == 200  # signed in: the password is not asked again


def test_the_setup_code_is_in_the_log_and_good_once(tmp_path: Path) -> None:
    client = _client(tmp_path)
    store = client.app.state.admin  # type: ignore[attr-defined]
    lines = client.app.state.logs.since(0, "WARNING")  # type: ignore[attr-defined]
    assert any(store.setup_code() in line.message for line in lines)
    _admin(client)
    assert store.setup_code() is None
    assert client.get("/admin/setup").headers["location"] == "/admin/login"
    code = "ABCD-1234"
    assert client.post("/admin/setup", data={"code": code, "name": "x", "password": PASSWORD}).status_code == 400


def test_the_accounts_file_is_private_and_holds_no_password(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    path = tmp_path / "state" / "people.json"
    if os.name != "nt":  # Windows has no POSIX permissions
        assert path.stat().st_mode & 0o777 == 0o600
    kept = json.loads(path.read_text())
    assert PASSWORD not in path.read_text() and kept["schema"] == 1
    assert [(entry["name"], entry["roles"]) for entry in kept["people"]] == [("boss", ["owner"])]
    assert not (tmp_path / "state" / "admin.json").exists()  # the operators' file of before is no longer written
    made = client.app.state.accounts.user("boss")  # type: ignore[attr-defined]
    assert made is not None and made.scopes == ()  # the owner's account opens no console by itself


def test_signing_in_is_needed_and_throttled(tmp_path: Path) -> None:
    client = _client(tmp_path)
    store = client.app.state.admin  # type: ignore[attr-defined]
    code = store.setup_code()
    client.post("/admin/setup", data={"code": code, "name": "boss", "password": PASSWORD})
    client.cookies.clear()
    assert client.get("/admin/").headers["location"] == "/admin/login"
    for _ in range(5):
        wrong = client.post("/admin/login", data={"name": "boss", "password": "wrong"})
        assert wrong.status_code == 401 and 'name="name" value="boss"' in wrong.text  # only the password is typed again
    assert client.post("/admin/login", data={"name": "boss", "password": PASSWORD}).status_code == 429


def test_the_session_cookie_is_strict_and_http_only(tmp_path: Path) -> None:
    client = _client(tmp_path)
    store = client.app.state.admin  # type: ignore[attr-defined]
    client.post("/admin/setup", data={"code": store.setup_code(), "name": "boss", "password": PASSWORD})
    cookie = client.post("/admin/login", data={"name": "boss", "password": PASSWORD}).headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie
    assert "Path=/admin" in cookie


def test_pages_carry_the_safety_headers(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    page = client.get("/admin/")
    assert page.status_code == 200
    assert page.headers["referrer-policy"] == "same-origin"
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert 'name="referrer" content="same-origin"' in page.text
    assert "http://" not in page.text
    assert "https://" not in page.text  # nothing is loaded from elsewhere


def test_a_post_without_the_csrf_token_is_refused(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    assert client.post("/admin/scan", data={"action": "scan"}).status_code == 403
    token = _csrf(client.get("/admin/").text)
    assert client.post("/admin/scan", data={"action": "scan", "csrf": token}).status_code == 303


def test_the_pages_answer_the_local_network_only(tmp_path: Path) -> None:
    far = _client(tmp_path, host="8.8.8.8")
    assert far.get("/admin/login").status_code == 403
    assert far.get("https://testserver/.well-known/lantern").status_code == 200  # the protocol is not behind this rule
    near = _client(tmp_path / "b", host="192.168.1.20")
    assert near.get("/admin/setup").status_code == 200
    open_ = _client(tmp_path / "c", host="8.8.8.8", lan_only=False)
    assert open_.get("/admin/setup").status_code == 200


def test_a_signed_out_request_to_the_state_is_refused(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    state = client.get("/admin/api/state")
    assert state.status_code == 200
    assert state.json()["pending"] == 0
    client.post("/admin/logout", data={"csrf": _csrf(client.get("/admin/").text)})
    assert client.get("/admin/api/state").status_code == 401


def test_the_overview_shows_the_hashing_progress(tmp_path: Path) -> None:
    client = _client(tmp_path, sources=True)
    (tmp_path / "games" / "Frost Garden [0100ABCD00010000][v0].nsp").write_bytes(b"x" * 4096)
    _admin(client)
    client.app.state.runtime.cycle(batch=0)  # type: ignore[attr-defined]
    state = client.get("/admin/api/state").json()
    assert (state["hashed"], state["pending"], state["pending_bytes"]) == (0, 1, 4096)
    assert state["sources"][0]["reachable"] is True
    page = client.get("/admin/").text
    assert "files verified: 0 of 1" in page and '<progress class="working" max="1" value="0"' in page
    client.app.state.runtime.cycle()  # type: ignore[attr-defined]
    state = client.get("/admin/api/state").json()
    assert (state["hashed"], state["pending"], state["apps"], state["titles"]) == (1, 0, 1, 1)
    answered = client.get("/admin/")
    assert "1, all verified" in answered.text and "<progress" not in answered.text


def test_a_pairing_is_approved_from_the_page(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    started = client.post(
        "/api/lantern/v1/pairing", json={"schema": 1, "device": "Kitchen <b>Switch</b>", "scopes": ["library"]}
    )
    assert started.status_code in (200, 201, 202), started.text
    page = client.get("/admin/pairings")
    assert "Kitchen &lt;b&gt;Switch&lt;/b&gt;" in page.text  # escaped
    pairing_id = re.search(r'action="/admin/pairings/(pr_[^"]+)"', page.text)
    assert pairing_id
    token = _csrf(page.text)
    bad = client.post(
        f"/admin/pairings/{pairing_id.group(1)}", data={"csrf": token, "decision": "approve", "user": "bad name!"}
    )
    assert bad.status_code == 400
    done = client.post(
        f"/admin/pairings/{pairing_id.group(1)}", data={"csrf": token, "decision": "approve", "user": "family"}
    )
    assert done.status_code == 303
    devices = client.get("/admin/devices")
    assert "Kitchen &lt;b&gt;Switch&lt;/b&gt;" in devices.text
    assert "family" in devices.text
    assert client.get("/admin/api/state").json()["waiting"] == 0


def test_a_pairing_can_be_refused_and_a_device_revoked(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    client.post("/api/lantern/v1/pairing", json={"schema": 1, "device": "Den", "scopes": ["library"]})
    page = client.get("/admin/pairings")
    pairing_id = re.search(r'action="/admin/pairings/(pr_[^"]+)"', page.text).group(1)  # type: ignore[union-attr]
    token = _csrf(page.text)
    assert client.post(f"/admin/pairings/{pairing_id}", data={"csrf": token, "decision": "refuse"}).status_code == 303
    assert client.get("/admin/api/state").json()["waiting"] == 0
    # a device that an account holds, then revoked from the page
    sql = tmp_path / "state" / "accounts.sqlite3"
    with SqliteAccounts(sql) as store:
        user = store.user("family") or store.create_user("family", ("library",))
        store.issue(user.name, "Phone", ("library",))
    devices = client.get("/admin/devices")
    revoke = re.search(r'href="/admin/devices/([^"]+)"', devices.text)
    assert (
        revoke
        and f'action="/admin/devices/{revoke[1]}/revoke"' in client.get(f"/admin/devices/{revoke[1]}/access").text
    )
    assert client.post(f"/admin/devices/{revoke.group(1)}/revoke", data={"csrf": token}).status_code == 303
    assert "Phone" not in client.get("/admin/devices").text


def test_the_logs_page_lists_lines_and_filters_by_level(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    logging.getLogger("lantern_bridge.test").warning("a visible warning")
    logging.getLogger("lantern_bridge.test").info("only at info")
    page = client.get("/admin/logs?level=WARNING")
    assert "a visible warning" in page.text
    assert "only at info" not in page.text
    assert "only at info" in client.get("/admin/logs?level=INFO").text


def test_the_static_files_are_served_and_no_other(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/admin/static/app.js").status_code == 200
    assert client.get("/admin/static/app.css").headers["content-type"].startswith("text/css")
    assert client.get("/admin/static/../admin.json").status_code in (404, 307, 308)
    assert client.get("/admin/static/secret.txt").status_code == 404
    for level in ("bad", "wait", "info"):  # the tab's icon with its dot, from here: the pages' policy takes no data:
        marked = client.get(f"/admin/static/bridge-{level}.svg")
        assert marked.headers["content-type"].startswith("image/svg+xml") and marked.text.count("<circle") == 2
    assert client.get("/admin/static/bridge-other.svg").status_code == 404
    assert "img-src 'self';" in client.get("/admin/login").headers["content-security-policy"]


def test_the_title_beside_the_shelf_is_a_piece_of_its_page(tmp_path: Path) -> None:
    client = _client(tmp_path, sources=True)
    (tmp_path / "games" / "Frost Garden [0100ABCD00010000][v0].nsp").write_bytes(b"x" * 4096)
    glance = "/admin/library/0100ABCD00010000/glance"
    assert client.get(glance).status_code == 303  # to the sign-in
    _admin(client)
    client.app.state.runtime.cycle(batch=1)  # type: ignore[attr-defined]
    assert f'data-glance="{glance}"' in client.get("/admin/library").text
    piece = client.get(glance)
    assert piece.status_code == 200 and "Frost Garden" in piece.text and "<html" not in piece.text
    assert 'href="/admin/library/0100ABCD00010000"' in piece.text
    assert client.get("/admin/library/0100FFFF00000000/glance").status_code == 404


def test_the_page_of_a_game_walks_the_library_by_name(tmp_path: Path) -> None:
    client = _client(tmp_path, sources=True)
    ids = ["0100ABCD00010000", "0100ABCD00020000", "0100ABCD00030000"]
    for name, ident in zip(["amber", "Birch", "cedar"], ids, strict=True):
        (tmp_path / "games" / f"{name} [{ident}][v0].nsp").write_bytes(name.encode() * 512)
    _admin(client)
    client.app.state.runtime.cycle(batch=10)  # type: ignore[attr-defined]
    middle = client.get(f"/admin/library/{ids[1]}").text
    assert f'rel="prev" href="/admin/library/{ids[0]}"' in middle
    assert f'rel="next" href="/admin/library/{ids[2]}"' in middle
    assert 'rel="prev" hidden' in client.get(f"/admin/library/{ids[0]}").text
    assert 'rel="next" hidden' in client.get(f"/admin/library/{ids[2]}").text
    for name in ("covers.js", "slide.js", "title.js", "title.css"):
        assert client.get(f"/admin/static/{name}").status_code == 200
