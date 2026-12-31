# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The encrypted backups of the consoles' apps: what is kept, what is offered, who sees what, and what erases them."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern import e2e
from lantern.digest import format_digest, sha256_hex
from lantern.uid import new_uid

from lantern_bridge.account.pages import RIGHTS
from lantern_bridge.admin import presets
from lantern_bridge.admin.permissions import may
from lantern_bridge.app import make_app
from lantern_bridge.app_backups import FOLDER, BridgeAppBackups, open_app_backups
from lantern_bridge.config import AppBackups, Config, ConfigError, load, parse_app_backups, parse_text
from test_account_pages import _bridge, _console, _operator, _pair, _post, _signed
from test_admin import PASSWORD, _colleague

API = "/api/lantern/v1"
GUARD, SHELF = "org.example.guard", "org.example.shelf"
KEY_ID = "0a1b2c3d4e5f6071"
SECRET = b"Aurora Quest, 41 minutes on Sunday"
OLD_FULL = tuple(s for s in presets.PRESETS["full"] if s != "app_backups")  # an account made before these backups
MIB = 1 << 20


def _seal(size: int = 500) -> bytes:
    """What a console sends, as far as this server can tell: the magic, the key id, then noise. The bridge comes with
    nothing to open a real one with."""
    return e2e.APP_MAGIC + bytes.fromhex(KEY_ID) + os.urandom(size - 16)


def _send(console: TestClient, data: bytes, homebrew: str = GUARD, parts: str | None = None) -> Any:
    return console.post(
        f"{API}/app-backups/{homebrew}?platform=switch",
        content=data,
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Digest": format_digest(sha256_hex(data)),
            "Lantern-Save-Encryption": f"{e2e.APP_SCHEME}; key_id={KEY_ID}",
            **({"Lantern-App-Backup-Parts": parts, "Lantern-App-Version": "1.5.0"} if parts else {}),
        },
    )


def _full(app: Any, user: str = "lea", name: str = "Switch") -> TestClient:
    return _console(app, _pair(app, user, name, presets.PRESETS["full"]))


def _offer(console: TestClient) -> tuple[int, Any]:
    """What the handshake says: the family, and whether a new backup is taken."""
    doc = console.get("/.well-known/lantern").json()
    return doc["features"].get("app_backups", 0), doc["limits"].get("app_backups_new", True)


def _ids(console: TestClient) -> list[str]:
    return [item["backup_id"] for item in console.get(f"{API}/app-backups").json()["items"]]


# -- the settings ---------------------------------------------------------------


def test_the_settings_have_bounds_and_keep_what_they_do_not_know() -> None:
    assert parse_app_backups(None) == AppBackups() == parse_text("").app_backups
    found = parse_app_backups({"enabled": False, "kept": 3, "later": "x"})
    assert (found.enabled, found.kept, found.size_mib) == (False, 3, 8) and found.table()["later"] == "x"


@pytest.mark.parametrize(
    "raw",
    [
        "yes",
        {"enabled": 1},
        {"size_mib": 0},
        {"size_mib": 65},
        {"kept": True},
        {"account_kept": "9"},
        {"device_mib": 4},  # smaller than one backup
        {"account_mib": 100},  # smaller than one console
    ],
)
def test_a_setting_out_of_bounds_is_refused(raw: object) -> None:
    with pytest.raises(ConfigError):
        parse_app_backups(raw)


def test_the_page_writes_the_settings(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    page = boss.get("/admin/config/app-backups").text
    form = {"name": "Test shelf", "app_backup_size_mib": "2", "app_backup_kept": "4", "app_backup_device_mib": "20"}
    assert 'name="app_backups" checked' in page
    assert _post(boss, "/admin/config/app-backups", "/admin/config/app-backups", **form).status_code == 303
    kept = load(tmp_path / "state" / "config.toml").app_backups
    assert (kept.enabled, kept.size_mib, kept.kept, kept.device_mib, kept.account_mib) == (False, 2, 4, 20, 256)
    refused = _post(
        boss, "/admin/config/app-backups", "/admin/config/app-backups", **{**form, "app_backup_size_mib": "30"}
    )
    assert refused.status_code == 400


# -- what a backup says it holds ------------------------------------------------


def _asked(console: TestClient) -> str | None:
    asked: str | None = console.get("/.well-known/lantern").json()["limits"].get("app_backup_parts")
    return asked


def _set_parts(boss: TestClient, value: str, **more: str) -> Any:
    return _post(boss, "/admin/config/asks", "/admin/config/asks", ask_app_backups=value, **more)


def test_the_parts_setting_stands(tmp_path: Path) -> None:
    assert AppBackups().parts == "optional" and parse_app_backups({"parts": "required"}).table()["parts"] == "required"
    with pytest.raises(ConfigError, match=r"app_backups\.parts"):
        parse_app_backups({"parts": "always"})


def test_what_a_backup_says_it_holds_is_kept_and_shown(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    assert _asked(console) == "optional"
    said = _send(console, _seal(), parts="settings, controls, later_kind").json()
    assert (said["parts"], said["app_version"]) == (["settings", "controls", "later_kind"], "1.5.0")
    assert _send(console, _seal(), SHELF).status_code == 201  # optional: saying nothing is taken too
    boss = _operator(app)
    device = app.state.accounts.devices("lea")[0].id
    for browser, path in (
        (boss, "/admin/accounts/lea"),
        (boss, f"/admin/devices/{device}"),
        (_signed(app), "/account/app-backups"),
    ):
        page = browser.get(path).text
        assert "Settings, Parental controls, later_kind" in page and "version 1.5.0" in page, path
        assert "Contents not said" in page, path


def test_required_takes_no_new_backup_that_says_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    assert _set_parts(boss, "required").status_code == 303
    console = _full(app)
    assert _asked(console) == "required"
    refused = _send(console, _seal())
    assert (refused.status_code, refused.json()["code"]) == (403, "forbidden")
    assert _send(console, _seal(), parts="settings").status_code == 201
    assert "1 choice required" in boss.get("/admin/config").text


def test_refusing_erases_what_was_said_once_confirmed(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    ident = _send(console, _seal(), parts="settings").json()["backup_id"]
    boss = _operator(app)
    page = boss.get("/admin/config/asks").text
    assert 'name="erase_app_parts"' in page and "1 backup says it." in page
    refused = _set_parts(boss, "refused")
    assert refused.status_code == 400 and "tick the box to confirm" in refused.text
    assert app.state.accounts.app_backups.told() == 1
    assert _set_parts(boss, "refused", erase_app_parts="on").status_code == 303
    assert app.state.admin_pages.config.app_backups.parts == "refused"
    index = json.loads((tmp_path / "state" / FOLDER / "index.json").read_text())
    assert [e["backup_id"] for e in index["backups"]] == [ident] and "parts" not in index["backups"][0]
    assert "app_version" not in index["backups"][0]
    assert "Contents not said" not in _signed(app).get("/account/app-backups").text


def test_a_bridge_that_refuses_asks_nothing_and_keeps_none(tmp_path: Path) -> None:
    app = _bridge(tmp_path, app_backups=AppBackups(parts="refused"))
    console = _full(app)
    assert _asked(console) is None
    said = _send(console, _seal(), parts="settings")
    assert said.status_code == 201 and "parts" not in said.json()


def test_a_start_keeps_what_was_said(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), _seal(), parts="settings")
    games = tmp_path / "games"
    config = app.state.runtime.config
    again = make_app(config, tmp_path / "state", run=False)
    assert games.is_dir() and again.state.accounts.app_backups.told() == 1


# -- a console, its person and the operator --------------------------------------------


def test_a_console_keeps_a_backup_that_nobody_here_can_read(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    app = _bridge(tmp_path)
    console = _full(app)
    assert _offer(console) == (1, True)
    limits = console.get("/.well-known/lantern").json()["limits"]
    assert (limits["app_backup_size"], limits["app_backups_kept"]) == (8 * MIB, 10)
    sealed = _seal()
    sent = _send(console, sealed)
    assert sent.status_code == 201
    ident = sent.json()["backup_id"]
    assert _send(console, sealed).status_code == 200 and _ids(console) == [ident]
    back = console.get(f"{API}/app-backups/{GUARD}/{ident}").content
    assert back == sealed
    # clear text sent by mistake is refused, and is nowhere afterwards
    assert _send(console, SECRET * 10).status_code == 400
    state = tmp_path / "state"
    written = b"".join(p.read_bytes() for p in state.rglob("*") if p.is_file())
    assert SECRET not in written and SECRET.decode() not in caplog.text
    if os.name == "posix":
        assert all(p.stat().st_mode & 0o077 == 0 for p in (state / FOLDER).rglob("*") if p.is_file())
    boss = _operator(app)
    device = app.state.accounts.devices("lea")[0].id
    for path in ("/admin/app-backups", "/admin/accounts/lea", f"/admin/devices/{device}"):
        page = boss.get(path).text
        assert f"{len(sealed)}\u00a0B" in page, path
        assert ident not in page and KEY_ID not in page, path
    assert GUARD in boss.get(f"/admin/devices/{device}").text


def test_the_library_gives_an_app_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), _seal())
    monkeypatch.setattr("lantern_bridge.account.pages.app_names", lambda library: {GUARD: "Guard <3"})
    page = _signed(app).get("/account/app-backups").text
    assert "Guard &lt;3" in page and GUARD not in page


def test_a_person_sees_and_erases_their_own_only(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    lea, tom = _full(app), _full(app, "tom", "Tom's console")
    first, second = (_send(lea, _seal(), h).json()["backup_id"] for h in (GUARD, SHELF))
    theirs = _send(tom, _seal()).json()["backup_id"]
    browser = _signed(app)
    page = browser.get("/account/app-backups").text
    assert first in page and second in page and theirs not in page and "Tom" not in page
    _post(browser, "/account/app-backups/erase", "/account/app-backups", id=theirs)
    assert _ids(tom) == [theirs]
    done = _post(browser, "/account/app-backups/erase", "/account/app-backups", id=first)
    assert done.headers["location"] == "/account/app-backups?m=backup_erased"
    assert _ids(lea) == [second] and lea.get(f"{API}/app-backups/{GUARD}/{first}").status_code == 404
    assert not (tmp_path / "state" / FOLDER / "data" / first).exists()
    _post(browser, "/account/app-backups/erase", "/account/app-backups")
    assert _ids(lea) == [] and _ids(tom) == [theirs]
    assert browser.post("/account/app-backups/erase", data={"csrf": "no"}).status_code == 403


def test_a_console_that_is_gone_leaves_its_backups_to_the_next_one(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    ident = _send(_full(app, name="Old Switch"), _seal()).json()["backup_id"]
    app.state.admin_pages.lantern.revoke_device(app.state.accounts.devices("lea")[0].id)
    assert "no longer paired" in _signed(app).get("/account/app-backups").text
    assert _ids(_full(app, name="New Switch")) == [ident]


# -- how much is kept ------------------------------------------------------------------


def test_what_a_console_and_an_account_keep_is_bounded(tmp_path: Path) -> None:
    limits = AppBackups(size_mib=1, kept=2, device_mib=2, account_mib=3, account_kept=4)
    app = _bridge(tmp_path, app_backups=limits)
    one, two = _full(app, name="One"), _full(app, name="Two")
    assert _send(one, _seal(MIB + 1)).status_code == 413  # larger than one may be
    kept = [_send(one, _seal(MIB)).json()["backup_id"] for _ in range(3)]
    assert _ids(one) == kept[:0:-1]  # the oldest of this app on this console went
    assert _send(one, _seal(MIB), SHELF).status_code == 413  # another app: this console is full, nothing goes
    assert _ids(one) == kept[:0:-1]
    assert _send(two, _seal(MIB)).status_code == 201  # another console has its own room
    assert _send(two, _seal(MIB), SHELF).status_code == 413  # but the account is full
    app.state.accounts.app_backups.forget("lea")
    small = [_send(c, _seal(), h).status_code for c in (one, two) for h in (GUARD, SHELF)]
    assert small == [201] * 4
    assert _send(two, _seal(), "org.example.third").status_code == 413  # four in the account already
    assert _send(two, _seal(), SHELF).status_code == 413  # a second of an app is one more too


def test_a_disk_that_refuses_keeps_nothing_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    kept = _send(console, _seal()).json()["backup_id"]
    from lantern._files import replace_file as real

    def full(path: Path, data: bytes) -> None:
        if path.name == "index.json":
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr("lantern.server.app_backups.replace_file", full)
    assert _send(console, _seal()).status_code == 503
    monkeypatch.undo()
    assert _ids(console) == [kept]
    assert [p.name for p in (tmp_path / "state" / FOLDER / "data").iterdir()] == [kept]


# -- off, closed, and unreadable --------------------------------------------------------


def test_turned_off_it_closes_while_something_is_kept_then_goes(tmp_path: Path) -> None:
    ident = _send(_full(_bridge(tmp_path)), _seal()).json()["backup_id"]
    state = tmp_path / "state"
    app = make_app(
        Config(uid=new_uid(), name="Test shelf", atlas=False, app_backups=AppBackups(enabled=False)), state, run=False
    )
    console = _full(app)
    assert _offer(console) == (1, False)
    assert _send(console, _seal()).status_code == 403
    assert console.get(f"{API}/app-backups/{GUARD}/{ident}").status_code == 200
    browser = _signed(app)
    assert "takes no new app backup" in browser.get("/account/app-backups").text
    assert "takes no new app backup" in _operator(app).get("/admin/app-backups").text
    _post(browser, "/account/app-backups/erase", "/account/app-backups", id=ident)
    assert _offer(console)[0] == 0 and console.get(f"{API}/app-backups").status_code == 404
    assert 'href="/account/app-backups"' not in browser.get("/account/me").text


@pytest.mark.parametrize("text", ['{"schema": 2, "backups": [{"later": 1}]}', "not json"])
def test_an_index_of_a_newer_bridge_or_broken_is_left_alone(tmp_path: Path, text: str) -> None:
    index = tmp_path / "state" / FOLDER / "index.json"
    index.parent.mkdir(parents=True)
    index.write_text(text)
    app = _bridge(tmp_path)
    console = _full(app)
    assert _offer(console)[0] == 0 and _send(console, _seal()).status_code == 404
    assert "cannot be read" in _operator(app).get("/admin/app-backups").text
    app.state.admin_pages.lantern.delete_account("lea")
    assert index.read_text() == text


def test_an_index_a_newer_bridge_writes_meanwhile_is_not_written_over(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    _send(console, _seal())
    index = tmp_path / "state" / FOLDER / "index.json"
    index.write_text('{"schema": 2}')
    assert _offer(console)[0] == 0
    app.state.admin_pages.lantern.delete_account("lea")  # the account goes, the file stays
    assert index.read_text() == '{"schema": 2}' and app.state.accounts.user("lea") is None


# -- the copy of an account, and its end ------------------------------------------------


def test_the_copy_of_an_account_holds_them_still_encrypted(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    sealed = _seal()
    entry = _send(_full(app), sealed).json()
    _send(_full(app, "tom"), _seal())
    found = zipfile.ZipFile(io.BytesIO(_signed(app).get("/account/export").content))
    name = f"app-backups/{entry['backup_id']}.bin"
    assert sorted(found.namelist()) == ["account.json", name] and found.read(name) == sealed
    (listed,) = json.loads(found.read("account.json"))["app_backups"]
    assert listed["file"] == name and listed["homebrew"] == GUARD and listed["size"] == len(sealed)


def test_deleting_the_account_erases_them_from_the_pages(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), _seal())
    _post(_operator(app), "/admin/accounts/lea/delete", "/admin/accounts/lea")
    assert app.state.accounts.app_backups.held() == []
    assert list((tmp_path / "state" / FOLDER / "data").iterdir()) == []


def test_the_command_line_erases_them_beside_a_running_server(tmp_path: Path) -> None:
    from lantern_bridge.__main__ import main

    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    path = tmp_path / "state" / "config.toml"
    path.write_text(app.state.runtime.config.to_toml())
    tom = _full(app, "tom")
    _send(_full(app), _seal())
    kept = _send(tom, _seal()).json()["backup_id"]
    assert main(["account", "delete", "--config", str(path), "lea", "--yes"]) == 0
    later = _send(tom, _seal()).json()["backup_id"]  # the running server does not bring the others back
    store = BridgeAppBackups(tmp_path / "state")
    assert [line.user for line in store.held()] == ["tom"] and _ids(tom) == [later, kept]


def test_bytes_no_entry_names_are_swept_once_old(tmp_path: Path) -> None:
    data = tmp_path / FOLDER / "data"
    data.mkdir(parents=True)
    for name in ("b_old", "b_new"):
        (data / name).write_bytes(b"x")
    os.utime(data / "b_old", (1, 1))
    assert open_app_backups(tmp_path) is not None
    assert [p.name for p in data.iterdir()] == ["b_new"]


# -- the right -------------------------------------------------------------------------


def test_the_right_is_given_never_gained(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    accounts.create_user("old", OLD_FULL)
    console = _console(app, _pair(app, "old", "Switch", presets.PRESETS["full"]))
    assert _offer(console)[0] == 0 and _send(console, _seal()).status_code == 403
    assert "may not send app backups" in _signed(app, "old").get("/account/app-backups").text
    boss = _operator(app)
    page = boss.get("/admin/app-backups").text
    assert re.search(r'name="give\.old" checked', page) and 'name="give.zoe">' in page and "give.lea" not in page
    assert _post(boss, "/admin/app-backups/rights", "/admin/app-backups").status_code == 400
    assert _post(boss, "/admin/app-backups/rights", "/admin/app-backups", **{"give.old": "on"}).status_code == 303
    assert set(accounts.user("old").scopes) == set(presets.PRESETS["full"])
    assert _send(console, _seal()).status_code == 403  # paired before: it has to pair again
    assert _send(_full(app, "old"), _seal()).status_code == 201


def test_the_presets_and_the_roles() -> None:
    assert "app_backups" in presets.PRESETS["full"] and "app_backups" in presets.PRESETS["child"]
    assert "app_backups" not in presets.PRESETS["guest"] and "app_backups" in RIGHTS
    assert may("manager", "GET", "/admin/app-backups") and may("manager", "POST", "/admin/app-backups/rights")
    assert not may("observer", "GET", "/admin/app-backups")


def test_an_operator_erases_an_accounts_and_the_account_stays(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    lea, tom = _full(app), _full(app, "tom")
    _send(lea, _seal()), _send(lea, _seal(), SHELF)
    kept = _send(tom, _seal()).json()["backup_id"]
    boss, at = _operator(app), "/admin/accounts/lea"
    assert 'name="user" value="lea"' in boss.get(at).text
    done = _post(boss, "/admin/app-backups/erase", at, user="lea")
    assert done.headers["location"].endswith("/accounts/lea?m=app_backups_erased")
    assert "were erased" in boss.get(at, params={"m": "app_backups_erased"}).text
    assert _ids(lea) == [] and _ids(tom) == [kept]  # still paired, and the others' are there
    assert len(list((tmp_path / "state" / FOLDER / "data").iterdir())) == 1
    (line,) = [e for e in app.state.runtime.history.events() if e.kind == "account_changed"]
    assert (line.subject, line.detail, line.actor) == ("lea", "app backups erased: 2", "boss")
    assert _post(boss, "/admin/app-backups/erase", at, user="nobody").status_code == 404


def test_only_an_administrator_erases_an_administrators(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("root", (*presets.PRESETS["full"], "admin"))
    _send(_full(app, "root"), _seal())
    boss = _operator(app)
    _colleague(app, "mia", "manager", PASSWORD)
    boss.cookies.clear()
    assert boss.post("/admin/login", data={"name": "mia", "password": PASSWORD}).status_code == 303
    at = "/admin/app-backups"
    assert 'action="/admin/app-backups/erase"' not in boss.get("/admin/accounts/root").text
    refused = _post(boss, "/admin/app-backups/erase", at, user="root")
    assert refused.status_code == 403 and len(app.state.accounts.app_backups.of("root")) == 1


def test_what_a_gone_account_left_is_shown_kept_and_erased_by_hand(tmp_path: Path) -> None:
    """After a restoration the accounts are gone, and the folder may have been copied by hand: nothing erases it
    alone."""
    app = _bridge(tmp_path)
    _send(_full(app), _seal())
    app.state.accounts.close()
    for file in (tmp_path / "state").glob("accounts.sqlite3*"):
        file.unlink()
    app = make_app(Config(uid=new_uid(), name="Again", atlas=False, update_check=False), tmp_path / "state", run=False)
    boss, at = _operator(app), "/admin/app-backups"
    page = boss.get(at).text
    assert "no such account any more" in page and 'value="lea"' in page and "/admin/accounts/lea" not in page
    assert _post(boss, f"{at}/erase", at, user="lea").headers["location"].endswith("/app-backups?m=app_backups_erased")
    assert app.state.accounts.app_backups.held() == []


def test_a_disk_that_refuses_to_erase_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), _seal())
    boss, at = _operator(app), "/admin/accounts/lea"

    def refuse(*_: Any) -> None:
        raise PermissionError(13, "no")

    monkeypatch.setattr(BridgeAppBackups, "_erase", refuse)
    failed = _post(boss, "/admin/app-backups/erase", at, user="lea")
    assert failed.status_code == 503 and "could not be erased" in failed.text
