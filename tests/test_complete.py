# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The complete copy: what it holds, that it comes back on a blank machine with every console still paired, and that
nothing which left before leaves again."""

from __future__ import annotations

import contextlib
import fnmatch
import gc
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import lantern_bridge
from lantern_bridge import age, backup, complete, passes, sealing, twins
from lantern_bridge.__main__ import main
from lantern_bridge.app import make_app
from lantern_bridge.backup import BackupError, Scheduled
from lantern_bridge.config import BackupPlan, FolderSource, load, save
from lantern_bridge.copies import FILE as RECORD
from lantern_bridge.copies import Record
from lantern_bridge.mail import ways
from test_account_pages import WORD, _bridge, _browser, _console, _operator, _pair, _signed
from test_age import KEY
from test_app_backups import GUARD, _ids, _seal, _send
from test_messages import _bodies, _write

PUBLIC = age.public_of(KEY)
API = "/api/lantern/v1"
FULL = ("library", "saves", "messages", "app_backups", "sync.read", "sync.write", "account")


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test asks the network whether another bridge is there, unless it says so."""
    monkeypatch.setattr(twins, "look", lambda *_, **__: None)


def _live(tmp_path: Path) -> tuple[Any, Any, Path]:
    """A bridge with people, a paired console, messages and an app's backup; the console; its settings."""
    app = _bridge(tmp_path, backup=BackupPlan(True, key=PUBLIC))
    config = tmp_path / "state" / "config.toml"
    save(config, app.state.runtime.config)
    console = _console(app, _pair(app, "lea", "Living room", FULL))
    app.state.runtime.cycle()
    assert _send(console, _seal()).status_code == 201
    assert _write(console, "Is Moss Garden any good?").status_code in (200, 201)
    return app, console, config


def _close(app: Any) -> None:
    """As when its process ends: Windows moves no file that is still open."""
    app.state.runtime.close()
    app.state.accounts.close()
    for one in gc.get_objects():
        if isinstance(one, sqlite3.Connection):
            one.close()


def _copy(config: Path, dest: Path, **how: Any) -> bytes:
    return complete.make(config.parent, config, dest, PUBLIC, **how)


def _again(tmp_path: Path, state: Path) -> Any:
    """The bridge started on a restored state."""
    return make_app(load(state / "config.toml"), state, run=False)


def _sql(path: Path, asked: str, *values: Any) -> list[Any]:
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        return db.execute(asked, values).fetchall()


# -- on a blank machine --------------------------------------------------------------------------------------------


def test_a_console_goes_on_with_the_token_it_has_on_a_blank_machine(tmp_path: Path) -> None:
    app, console, config = _live(tmp_path)
    _signed(app)  # lea has a password
    _operator(app)
    held = _ids(console)
    uid = app.state.runtime.config.uid
    secret = sealing.Sealer(config.parent).seal("the secret of a second factor", "two-factor:account:lea")
    out = tmp_path / "copy.age"
    opens = _copy(config, out)
    assert complete.check(out, config.parent, file_key=opens).copy.holds["consoles"] == 1

    blank = tmp_path / "elsewhere" / "state"
    done = complete.restore(out, blank, blank / "config.toml", KEY)
    assert done.copy.holds["accounts"] == 3 and done.copy.holds["app_backups"] == 1 and done.access is None
    back = _again(tmp_path, blank)
    assert back.state.runtime.config.uid == uid
    token = console.headers["authorization"].removeprefix("Bearer ")
    same = _console(back, token)
    assert same.get(f"{API}/account").json()["name"] == "lea"
    back.state.runtime.cycle()
    assert same.get(f"{API}/apps?platform=switch").json()["items"]
    assert _ids(same) == held and same.get(f"{API}/app-backups/{GUARD}/{held[0]}").status_code == 200
    assert _bodies(same) == ["Is Moss Garden any good?"]
    assert _browser(back).post("/account/login", data={"name": "lea", "password": WORD}).status_code == 200
    assert not back.state.admin.setup_code()  # its operator is there
    assert sealing.Sealer(blank).open(secret, "two-factor:account:lea") == "the secret of a second factor"
    assert not list(blank.glob(".copying-*"))


def test_what_the_restoration_replaces_is_kept_beside_it(tmp_path: Path) -> None:
    app, _, config = _live(tmp_path)
    state, out = config.parent, tmp_path / "copy.age"
    _copy(config, out)
    app.state.accounts.create_user("later", ("library",))
    key = passes.signing_key(state)
    _close(app)
    (state / "prod.keys").write_text("mine")
    complete.restore(out, state, config, KEY)
    names = "SELECT name FROM users ORDER BY name"
    assert _sql(state / "accounts.sqlite3", names) == [("lea",), ("zoe",)]
    assert _sql(state / "accounts.sqlite3.before-restore", names) == [("later",), ("lea",), ("zoe",)]
    assert (state / "app-backups.before-restore" / "index.json").exists() and (state / "prod.keys").exists()
    # What was signed and withdrawn since the copy is not known any more: nothing that was signed before is good.
    assert not (state / passes.FILE).exists() and (state / f"{passes.FILE}.before-restore").exists()
    assert key is not None and passes.signing_key(state) != key
    complete.restore(out, state, config, KEY)  # and once more over what was kept
    assert _sql(state / "accounts.sqlite3.before-restore", names) == [("lea",), ("zoe",)]


def test_a_restoration_that_fails_half_way_puts_everything_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _, config = _live(tmp_path)
    out = tmp_path / "copy.age"
    _copy(config, out)
    _close(app)
    before = {p.relative_to(config.parent): p.read_bytes() for p in config.parent.rglob("*") if p.is_file()}
    move, left = shutil.move, [5]

    def failing(source: Any, target: Any) -> Any:
        left[0] -= 1
        if left[0] == 0:
            raise OSError("the disk is full")
        return move(source, target)

    monkeypatch.setattr(shutil, "move", failing)
    with pytest.raises(OSError, match="full"):
        complete.restore(out, config.parent, config, KEY)
    after = {p.relative_to(config.parent): p.read_bytes() for p in config.parent.rglob("*") if p.is_file()}
    assert after == before and not Record(config.parent).get("restored")


def test_a_file_the_running_bridge_holds_is_said_in_words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, _, config = _live(tmp_path)
    _copy(config, tmp_path / "copy.age")
    _close(app)

    def held(source: Any, target: Any) -> None:
        raise PermissionError(13, "used by another process", str(source))

    monkeypatch.setattr(os, "replace", held)
    with pytest.raises(BackupError, match="is the bridge stopped"):
        complete.restore(tmp_path / "copy.age", config.parent, config, KEY)


# -- what it holds ---------------------------------------------------------------------------------------------------


def test_every_file_of_the_state_is_held_or_left_out_on_purpose(tmp_path: Path) -> None:
    app, _, config = _live(tmp_path)
    _operator(app)
    sealing.Sealer(config.parent).seal("x", "y")
    app.state.runtime.archiver.run_once()
    app.state.runtime.halt()
    held = {"config.toml", complete.KEY, *complete.DATABASES, *complete.DOCUMENTS, *complete.FOLDERS, complete.IMAGES}
    for path in config.parent.iterdir():
        name = path.name.removesuffix("-wal").removesuffix("-shm")
        left = any(fnmatch.fnmatch(name, pattern) for pattern in complete.LEFT_OUT)
        assert (name in held) != left, f"{name}: say in complete.py whether a complete copy holds it"


def test_every_store_of_the_source_is_held_or_left_out_on_purpose() -> None:
    """The files a bridge makes only in some settings: their names, as the source says them."""

    said: set[str] = set()
    for path in Path(lantern_bridge.__file__).parent.rglob("*.py"):
        said |= set(re.findall(r'"([a-z][a-z-]*\.sqlite3)"', path.read_text(encoding="utf-8")))
    assert said and all(
        (name in complete.DATABASES) != any(fnmatch.fnmatch(name, pattern) for pattern in complete.LEFT_OUT)
        for name in said
    ), said - set(complete.DATABASES)


def test_the_apps_backups_can_be_left_out(tmp_path: Path) -> None:
    _app, _, config = _live(tmp_path)
    whole, light = tmp_path / "whole.age", tmp_path / "light.age"
    _copy(config, whole)
    _copy(config, light, app_backups=False)
    blank = tmp_path / "blank"
    done = complete.restore(light, blank, blank / "config.toml", KEY)
    assert done.copy.holds["app_backups"] == 0 and not (blank / "app-backups").exists()


def test_nobody_reads_it_without_the_key(tmp_path: Path) -> None:
    _, _, config = _live(tmp_path)
    out = tmp_path / "copy.age"
    _copy(config, out)
    raw = out.read_bytes()
    for word in (b"Living room", b"manifest", b"SQLite"):
        assert word not in raw
    with pytest.raises(BackupError, match="does not open"):
        complete.check(out, config.parent, age.new_key())
    with pytest.raises(BackupError, match="recovery key"):
        complete.check(out, config.parent)
    assert os.name == "nt" or out.stat().st_mode & 0o077 == 0


def test_a_damaged_copy_is_refused_and_nothing_is_touched(tmp_path: Path) -> None:
    app, _, config = _live(tmp_path)
    out = tmp_path / "copy.age"
    _copy(config, out)
    _close(app)
    raw = bytearray(out.read_bytes())
    raw[len(raw) // 2] ^= 1
    out.write_bytes(raw)
    with pytest.raises(BackupError, match="damaged"):
        complete.restore(out, config.parent, config, KEY)
    assert not list(config.parent.glob("*.before-restore"))


def _made(path: Path, files: dict[str, bytes]) -> Path:
    def fill(archive: zipfile.ZipFile) -> None:
        for name, data in files.items():
            archive.writestr(name, data)

    complete._write(path, PUBLIC, fill)
    return path


@pytest.mark.parametrize(
    ("manifest", "more", "why"),
    [
        (b"{}", {}, "no schema"),
        (b"no", {}, "not readable"),
        (b'{"schema": 2, "kind": "complete"}', {}, "schema 2"),
        (b'{"schema": true, "kind": "complete"}', {}, "no schema"),
        (b'{"schema": 1, "kind": "access"}', {}, "not a complete copy"),
        (b'{"schema": 1, "kind": "complete"}', {"../evil": b"x"}, "does not restore"),
        (b'{"schema": 1, "kind": "complete"}', {"app-backups/data/../../evil": b"x"}, "does not restore"),
        (b'{"schema": 1, "kind": "complete"}', {"later.sqlite3": b"x"}, "does not restore"),
        (b'{"schema": 1, "kind": "complete", "later": 1}', {}, "no settings"),  # an unknown field is skipped
    ],
)
def test_what_this_version_does_not_know_is_refused(
    tmp_path: Path, manifest: bytes, more: dict[str, bytes], why: str
) -> None:
    path = _made(tmp_path / "x.age", {"manifest.json": manifest, **more})
    with pytest.raises(BackupError, match=why):
        complete.restore(path, tmp_path / "s", tmp_path / "s" / "config.toml", KEY)
    assert not (tmp_path / "s" / "config.toml").exists() and not (tmp_path / "evil").exists()


# -- nothing leaves twice --------------------------------------------------------------------------------------------


def test_what_waited_to_leave_does_not_leave_again(tmp_path: Path) -> None:
    _app, console, config = _live(tmp_path)
    state, now = config.parent, time.time()
    console.get(f"{API}/sync/wishlist")
    _sql(
        state / "mail.sqlite3",
        "INSERT INTO letters (id, kind, name, created, state, made, next_at, until, content) "
        "VALUES ('l1', 'access', 'lea', '', 'waiting', ?, ?, ?, 'sealed')",
        now, now, now + 9999,
    )  # fmt: skip
    hooks = state / "api-events.sqlite3"
    _sql(hooks, "INSERT INTO events (id, type, ts, body) VALUES ('e1', 'backup.done', ?, '{}')", now)
    _sql(
        hooks,
        "INSERT INTO destinations (id, name, url, secret, types, agreed, created, failures, failing_since) "
        "VALUES ('d1', 'Bot', 'https://hook.example.org/', 's', '[]', '[]', ?, 4, ?)",
        now, now,
    )  # fmt: skip
    _sql(hooks, "INSERT INTO deliveries (event, destination, state, next_at) VALUES (1, 'd1', 'waiting', ?)", now)
    _sql(
        state / "outbox.sqlite3",
        "INSERT INTO outbox (id, owner, fields, revision, changed, leaves) VALUES ('o1', 'boss', '{}', 1, ?, ?)",
        now, now + 60,
    )  # fmt: skip
    _sql(
        state / "notices.sqlite3",
        "INSERT INTO lines (kind, name, created, subject, count, facts, at, due) VALUES ('a','lea','','x',1,'{}',?,?)",
        now, now,
    )  # fmt: skip
    top = _sql(hooks, "SELECT max(seq) FROM events")[0][0]
    out = tmp_path / "copy.age"
    _copy(config, out)
    blank = tmp_path / "blank"
    done = complete.restore(out, blank, blank / "config.toml", KEY)
    assert done.dropped == 4
    assert _sql(blank / "mail.sqlite3", "SELECT state, why, content FROM letters") == [("failed", "restored", None)]
    assert "restored" in ways.WHY and ways.WHY["restored"] == complete.MISSED
    assert _sql(blank / "api-events.sqlite3", "SELECT count(*) FROM deliveries") == [(0,)]
    # what was dropped does not count against whoever is called: its tally starts at the restoration
    [(failures, failing, since)] = _sql(
        blank / "api-events.sqlite3", "SELECT failures, failing_since, since FROM destinations"
    )
    assert (failures, failing) == (0, None) and since > 0
    assert _sql(blank / "outbox.sqlite3", "SELECT missed FROM outbox") == [(complete.MISSED,)]
    assert _sql(blank / "notices.sqlite3", "SELECT sent FROM lines") == [(1,)]
    _sql(blank / "api-events.sqlite3", "INSERT INTO events (id, type, ts, body) VALUES ('e2', 'x', ?, '{}')", now)
    assert _sql(blank / "api-events.sqlite3", "SELECT max(seq) FROM events")[0][0] > top + 1000


@pytest.mark.parametrize(("starts", "kept"), [(-60, 0), (86400, 1)])
def test_a_maintenance_of_then_is_over_and_one_to_come_is_kept(tmp_path: Path, starts: int, kept: int) -> None:
    app, _, config = _live(tmp_path)
    app.state.maintenance.plan(lasts=3600)
    _sql(config.parent / "maintenance.sqlite3", "UPDATE windows SET start = ?", time.time() + starts)
    out, blank = tmp_path / "copy.age", tmp_path / "blank"
    _copy(config, out)
    complete.restore(out, blank, blank / "config.toml", KEY)
    assert _sql(blank / "maintenance.sqlite3", "SELECT count(*) FROM windows WHERE ended IS NULL") == [(kept,)]


def test_the_games_found_by_the_first_scan_are_no_news(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, _, config = _live(tmp_path)
    out, blank = tmp_path / "copy.age", tmp_path / "blank"
    _copy(config, out)
    complete.restore(out, blank, blank / "config.toml", KEY)
    (tmp_path / "games" / "Lantern Bay [0100ABCD00030000][v0].nsp").write_bytes(b"bay" * 99)  # came after the copy
    back = _again(tmp_path, blank)
    told: list[int] = []
    monkeypatch.setattr(back.state.runtime.webhooks, "scanned", lambda *found: told.append(found[2].added))
    back.state.runtime.cycle()
    assert told == [] and Record(blank).get("restored")["quiet"] is False  # type: ignore[index]
    (tmp_path / "games" / "Paper Kites [0100ABCD00040000][v0].nsp").write_bytes(b"kite" * 99)
    back.state.runtime._scanned_at = None
    back.state.runtime.cycle()
    assert told == [1]


# -- the accesses ----------------------------------------------------------------------------------------------------


def _scheduled(config: Path) -> Scheduled:
    return Scheduled(load(config).backup, config.parent, config)


def test_what_was_taken_back_since_the_copy_stays_so(tmp_path: Path) -> None:
    app, console, config = _live(tmp_path)
    accounts = app.state.accounts
    lost = _console(app, _pair(app, "lea", "Lost", FULL))
    gone = _console(app, _pair(app, "zoe", "Hers", ("library",)))
    schedule = _scheduled(config)
    name = schedule.run_once(now=time.time() - 3600)
    assert name is not None and name.endswith(".age"), schedule.error
    accounts.revoke(next(d.id for d in accounts.devices("lea") if d.device == "Lost"))
    accounts.delete_user("zoe")
    new = _console(app, _pair(app, "lea", "Brand new", FULL))
    assert schedule.refresh_access() is True and schedule.refresh_access() is False
    console.get(f"{API}/account")  # a visit is no change
    assert schedule.refresh_access() is False

    blank = tmp_path / "blank"
    done = complete.restore(schedule.directory / name, blank, blank / "config.toml", KEY)
    assert done.access is not None and done.gone == 1 and done.closed == 0
    back = _again(tmp_path, blank)
    codes = [
        _console(back, one.headers["authorization"].removeprefix("Bearer ")).get(f"{API}/account").status_code
        for one in (console, lost, gone, new)
    ]
    assert codes == [200, 401, 401, 200]
    assert "zoe" not in str(_sql(blank / "diary.sqlite3", "SELECT * FROM activity"))
    was = tmp_path / "was"
    done = complete.restore(schedule.directory / name, was, was / "config.toml", KEY, as_it_was=True)
    assert done.access is None and _sql(was / "accounts.sqlite3", "SELECT count(*) FROM devices") == [(3,)]


def test_without_newer_accesses_the_open_doors_are_closed(tmp_path: Path) -> None:
    app, _, config = _live(tmp_path)
    app.state.people.make_link(app.state.accounts.user("lea"))
    assert main(["invite", "--config", str(config), "--user", "lea"]) == 0
    out, blank = tmp_path / "copy.age", tmp_path / "blank"
    _copy(config, out)
    done = complete.restore(out, blank, blank / "config.toml", KEY)
    assert done.closed == 2 and done.access is None
    assert _sql(blank / "accounts.sqlite3", "SELECT count(*) FROM invitations") == [(0,)]
    assert '"link"' not in (blank / "people.json").read_text()


def test_the_accesses_of_another_bridge_or_key_are_not_taken(tmp_path: Path) -> None:
    _app, _, config = _live(tmp_path)
    folder = tmp_path / "copies"
    folder.mkdir()
    _copy(config, folder / "copy.age", now=1_000.0)
    other = tmp_path / "other"
    other.mkdir()
    save(other / "config.toml", replace(load(config), uid="0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a"))
    for state, public in ((other, PUBLIC), (config.parent, age.public_of(age.new_key()))):
        complete.write_access(state, state / "config.toml", folder, public)
        blank = tmp_path / f"blank-{state.name}"
        assert complete.restore(folder / "copy.age", blank, blank / "config.toml", KEY).access is None


def test_a_seal_key_named_by_the_environment_must_be_the_one_of_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, _, config = _live(tmp_path)
    sealing.Sealer(config.parent).seal("x", "y")
    out, blank, secret = tmp_path / "copy.age", tmp_path / "blank", tmp_path / "secret" / "seal"
    _copy(config, out)
    monkeypatch.setenv(sealing.VARIABLE, str(secret))
    complete.restore(out, blank, blank / "config.toml", KEY)
    assert secret.read_bytes() == (config.parent / "seal.key").read_bytes() and not (blank / "seal.key").exists()
    secret.write_text("A" * 43 + "=")
    with pytest.raises(BackupError, match="another key"):
        complete.restore(out, blank, blank / "config.toml", KEY)


# -- the schedule and what is remembered -----------------------------------------------------------------------------


def test_the_schedule_writes_checks_and_rotates_complete_copies(tmp_path: Path) -> None:
    _app, _, config = _live(tmp_path)
    plan = replace(load(config).backup, keep=2)
    plain = Scheduled(replace(plan, key=None), config.parent, config)
    old = plain.run_once(now=1_790_000_000)
    schedule = Scheduled(plan, config.parent, config)
    made = [schedule.run_once(now=1_790_000_000 + n * 86400) for n in (1, 2)]
    kept = [p.name for p in backup.archives(schedule.directory)]
    assert kept == made and old is not None and old.endswith(".zip")  # the plain ones go in their turn
    assert schedule.last() == 1_790_000_000 + 2 * 86400
    record = Record(config.parent)
    copied, checked = record.get("copy"), record.get("checked")
    assert copied is not None and checked is not None and copied["name"] == made[1] == checked["name"]
    assert copied["holds"]["consoles"] == 1 and copied["size"] > 0


def test_a_copy_that_would_not_come_back_is_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, _, config = _live(tmp_path)
    schedule = _scheduled(config)
    good = schedule.run_once(now=1_790_000_000)

    def refuse(*_: Any, **__: Any) -> None:
        raise BackupError("accounts.sqlite3 fails its integrity check")

    monkeypatch.setattr(complete, "_sound", refuse)
    assert schedule.run_once(now=1_790_090_000) is None and "integrity" in (schedule.error or "")
    assert [p.name for p in backup.archives(schedule.directory)] == [good]
    assert not list(schedule.directory.glob(".*.partial"))


def test_the_record_leaves_a_newer_one_alone(tmp_path: Path) -> None:
    record = Record(tmp_path)
    assert record.get("copy") is None and record.restorations == 0
    assert record.set(copy={"at": 1, "later": 2}) and record.get("copy") == {"at": 1, "later": 2}
    record.set(checked={"at": 3})
    assert record.get("copy") == {"at": 1, "later": 2}
    newer = json.dumps({"schema": 2, "copy": {"at": 9}, "restored": {"count": 4}})
    (tmp_path / RECORD).write_text(newer)
    assert record.get("copy") is None and record.restorations == 0
    assert record.set(copy={"at": 1}) is False and (tmp_path / RECORD).read_text() == newer


def test_the_loop_writes_the_accesses_by_itself(tmp_path: Path) -> None:
    _app, _, config = _live(tmp_path)
    (config.parent / ".copying-left").mkdir()
    schedule = Scheduled(replace(load(config).backup, enabled=False), config.parent, config)
    stop = threading.Event()
    stop.set()
    schedule.run(stop)
    assert not (config.parent / ".copying-left").exists()
    wait = threading.Event()
    thread = threading.Thread(target=schedule.run, args=(wait,))
    thread.start()
    until = time.monotonic() + 20
    while not (schedule.directory / complete.ACCESS).exists() and time.monotonic() < until:
        time.sleep(0.02)
    wait.set()
    thread.join()
    assert (schedule.directory / complete.ACCESS).exists() and backup.archives(schedule.directory) == []


# -- the command line ------------------------------------------------------------------------------------------------


def test_the_command_line_makes_the_key_the_copy_and_the_restoration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _bridge(tmp_path)
    config = tmp_path / "state" / "config.toml"
    save(config, app.state.runtime.config)
    token = _pair(app, "lea", "Living room", FULL)
    out, key = tmp_path / "copy.age", tmp_path / "key.txt"
    assert main(["backup", "--complete", "--config", str(config), "-o", str(out)]) == 1
    assert "recovery-key" in capsys.readouterr().err
    assert main(["recovery-key", "--config", str(config)]) == 0
    key.write_text(capsys.readouterr().out.split("\n\n")[1])
    plan = load(config).backup
    assert plan.enabled and plan.key == age.public_of(key.read_text())
    assert key.read_text().strip() not in config.read_text()
    assert main(["recovery-key", "--config", str(config)]) == 1
    assert main(["backup", "--complete", "--config", str(config), "-o", str(out)]) == 0
    assert "2 accounts, 1 paired consoles" in capsys.readouterr().out
    blank = tmp_path / "blank" / "config.toml"
    typed = ["--key-file", str(key)]
    assert main(["restore", "--config", str(blank), str(out), "--check", *typed]) == 0
    assert "can be restored" in capsys.readouterr().out and not blank.exists()
    monkeypatch.setattr(twins, "look", lambda *_: twins.Twin("https://shelf.example.org", "x", 0))
    assert main(["restore", "--config", str(blank), str(out), *typed]) == 1
    assert "shelf.example.org" in capsys.readouterr().err and not blank.exists()
    assert main(["restore", "--config", str(blank), str(out), "--anyway", *typed]) == 0
    assert "not known" in capsys.readouterr().out
    assert _console(_again(tmp_path, blank.parent), token).get(f"{API}/account").status_code == 200
    key.write_text("not a key")
    assert main(["restore", "--config", str(blank), str(out), *typed]) == 1


def test_an_old_backup_is_still_restored(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _app, _, config = _live(tmp_path)
    out, blank = tmp_path / "old.zip", tmp_path / "blank" / "config.toml"
    backup.make(config.parent, config, out)
    assert main(["restore", "--config", str(blank), str(out)]) == 0
    assert load(blank).uid == load(config).uid and FolderSource is type(load(blank).sources[0])
