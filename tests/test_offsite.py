# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The sealed copies sent off the machine: the three stores, the sending and its checks, and a restoration from
there."""

from __future__ import annotations

import logging
import shutil
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fake_stores import KEY_ID, PASSWORD, SECRET, USER, FakeSftp, FakeStore
from lantern_bridge import addresses, age, complete, offsite, remote
from lantern_bridge.__main__ import main
from lantern_bridge.admin.permissions import confirmed, may
from lantern_bridge.backup import Scheduled
from lantern_bridge.config import BackupPlan, ConfigError, Offsite, load, parse_offsite, save
from lantern_bridge.remote.s3 import S3Store, signature
from test_account_pages import _bridge, _pair
from test_age import KEY
from test_backup_page import PAGE, _send, _with_key

LOCAL = ("127.0.0.1",)


@pytest.fixture
def fake() -> Iterator[FakeStore]:
    server = FakeStore()
    yield server
    server.close()


@pytest.fixture
def sftp(tmp_path: Path) -> Iterator[FakeSftp]:
    server = FakeSftp(tmp_path / "sftp-root")
    yield server
    server.close()


def _target(kind: str, fake: Any, **more: Any) -> remote.Target:
    given: dict[str, Any] = {
        "s3": {"url": f"{fake.url}/bucket/bridge", "user": KEY_ID, "secret": SECRET},
        "webdav": {"url": f"{fake.url}/dav/bridge", "user": USER, "secret": PASSWORD},
        "sftp": {"url": f"{fake.url}/copies/bridge", "user": USER, "secret": PASSWORD},
    }[kind]
    if kind == "sftp":
        given["host_key"] = fake.fingerprint
    wanted: dict[str, Any] = {"agreed": LOCAL} | given | more
    return remote.Target(kind, **wanted)


def test_the_signature_is_the_one_of_amazons_own_example() -> None:
    headers = signature(
        "GET", "/test.txt", {}, {"Host": "examplebucket.s3.amazonaws.com", "Range": "bytes=0-9"},
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        user="AKIAIOSFODNN7EXAMPLE", secret="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1", now=1369353600,
    )  # fmt: skip
    assert headers["Authorization"].endswith("f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")


@pytest.mark.parametrize("kind", ["s3", "webdav", "sftp"])
def test_a_folder_takes_gives_back_and_deletes(kind: str, tmp_path: Path, fake: FakeStore, sftp: FakeSftp) -> None:
    server: Any = sftp if kind == "sftp" else fake
    local = tmp_path / "local"
    local.write_bytes(bytes(range(256)) * 9000)
    with closing(remote.open_store(_target(kind, server))) as store:
        assert store.list() == []
        store.put("a b.age", local)
        assert store.list() == [remote.Entry("a b.age", local.stat().st_size)]
        assert store.size("a b.age") == local.stat().st_size and store.size("none") is None
        assert b"".join(store.read("a b.age")) == local.read_bytes()
        assert b"".join(store.read("a b.age", 1000, 70_000)) == local.read_bytes()[1000:71_000]
        assert b"".join(store.read("a b.age", 2_000_000)) == local.read_bytes()[2_000_000:]
        store.delete("a b.age")
        store.delete("a b.age")
        assert store.list() == []
        with pytest.raises(remote.StoreError, match="protocol"):
            store.delete("../outside")


def test_a_large_file_goes_to_s3_in_parts(tmp_path: Path, fake: FakeStore) -> None:
    local = tmp_path / "local"
    local.write_bytes(b"x" * 250_000)
    with closing(S3Store(_target("s3", fake), part=100_000)) as store:
        store.put("big", local)
    assert fake.files["/bucket/bridge/big"] == local.read_bytes() and not fake.uploads
    fake.full = True
    with closing(S3Store(_target("s3", fake), part=100_000)) as store, pytest.raises(remote.StoreError, match="full"):
        store.put("big2", local)
    assert not fake.uploads  # no parts left to pay for


@pytest.mark.parametrize("kind", ["s3", "webdav", "sftp"])
def test_a_wrong_password_is_said_without_showing_it(
    kind: str, fake: FakeStore, sftp: FakeSftp, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    server: Any = sftp if kind == "sftp" else fake
    with (
        closing(remote.open_store(_target(kind, server, secret="not-the-one"))) as store,
        pytest.raises(remote.StoreError) as error,
    ):
        store.list()
    assert error.value.why == "refused"
    assert "not-the-one" not in str(error.value) + caplog.text and "not-the-one" not in repr(store)


def test_no_password_leaves_for_an_sftp_server_whose_key_was_not_agreed_to(sftp: FakeSftp) -> None:
    for host_key, why in ((None, "host_key"), ("SHA256:another", "host_key_changed")):
        with (
            closing(remote.open_store(_target("sftp", sftp, host_key=host_key))) as store,
            pytest.raises(remote.StoreError) as error,
        ):
            store.list()
        assert (error.value.why, error.value.seen) == (why, (sftp.fingerprint,))
    assert sftp.tried_passwords == []


def test_an_sftp_server_takes_a_private_key(sftp: FakeSftp) -> None:
    key = sftp.client_key.export_private_key().decode()
    with closing(remote.open_store(_target("sftp", sftp, secret="", private_key=key))) as store:
        assert store.list() == []
    with (
        closing(remote.open_store(_target("sftp", sftp, private_key="rubbish"))) as store,
        pytest.raises(remote.StoreError, match="private_key"),
    ):
        store.list()


def test_the_address_is_judged_as_a_webhooks_is(fake: FakeStore) -> None:
    def why(target: remote.Target, *found: str) -> str:
        with (
            closing(remote.open_store(target, lambda *_: list(found))) as store,
            pytest.raises(remote.StoreError) as error,
        ):
            store.list()
        return error.value.why

    plain = _target("s3", fake, agreed=())
    assert why(plain, "127.0.0.1") == addresses.NOT_AGREED
    assert why(plain, "169.254.169.254") == addresses.FORBIDDEN
    assert why(plain, "93.184.216.34") == addresses.NOT_HTTPS
    assert why(replace(_target("s3", fake), own_port=fake.port), "127.0.0.1") == addresses.ITSELF
    assert why(replace(_target("sftp", FakeSftpAddress), agreed=()), "192.168.1.9") == addresses.NOT_AGREED


class FakeSftpAddress:
    url, fingerprint = "sftp://nas.example.org", "SHA256:x"


def test_the_settings_refuse_what_cannot_be_a_destination() -> None:
    good = {"kind": "s3", "url": "https://s3.example.org/bucket", "keep": 3, "later": 1}
    plan = parse_offsite(good)
    assert plan is not None and plan.table()["later"] == 1
    for bad in (
        {**good, "kind": "ftp"},
        {**good, "url": "https://s3.example.org"},
        {**good, "url": "https://me:pw@s3.example.org/b"},
        {**good, "keep": 0},
        {"kind": "sftp", "url": "https://nas.example.org/x"},
    ):
        with pytest.raises(ConfigError):
            parse_offsite(bad)


def _away(tmp_path: Path, fake: FakeStore, keep: int = 2) -> tuple[Scheduled, list[tuple[str, dict[str, Any]]]]:
    """A bridge with an account and a console, a recovery key, and an S3 to send to."""
    app = _bridge(tmp_path)
    _pair(app, "lea", "Living room", ("library",))
    state, settings = tmp_path / "state", tmp_path / "state" / "config.toml"
    config = load(settings) if settings.exists() else app.state.runtime.config
    destination = Offsite("s3", f"{fake.url}/bucket/bridge", KEY_ID, keep=keep, agreed=LOCAL)
    config.backup = BackupPlan(True, key=age.public_of(KEY), offsite=destination)
    save(settings, config)
    offsite.State(state).keep_secret(destination, "secret", SECRET)
    events: list[tuple[str, dict[str, Any]]] = []
    held = Scheduled(
        load(settings).backup, state, settings, lambda kind, **more: events.append((kind, more)), uid=config.uid
    )
    return held, events


def test_each_copy_is_sent_sealed_read_back_and_the_old_ones_go(tmp_path: Path, fake: FakeStore) -> None:
    held, events = _away(tmp_path, fake)
    sender = held.sender
    assert sender is not None and not sender.due()
    now = time.time()
    for n in range(3):
        assert held.run_once(now + n) is not None
        assert sender.due()
        assert sender.run_once()
        assert not sender.due()
    there = sorted(name.rsplit("/", 1)[1] for name in fake.files)
    assert len(there) == 2 and all(name.startswith(f"lantern-bridge-{sender.mark}-") for name in there)
    assert all(data.startswith(age.INTRO) and b"Living room" not in data for data in fake.files.values())
    assert sender.newest() is not None and sender.sent["name"] == sender.newest().name  # type: ignore[union-attr]
    assert [kind for kind, _ in events].count("backup_sent") == 3
    assert held.refresh_access() and sender.due()
    assert sender.run_once()
    assert f"/bucket/bridge/{offsite.access_name(sender.mark)}" in fake.files
    assert SECRET.encode() not in (tmp_path / "state" / "offsite.json").read_bytes()
    assert SECRET not in (tmp_path / "state" / "config.toml").read_text()


def test_a_send_that_fails_is_told_once_and_tried_again(tmp_path: Path, fake: FakeStore) -> None:
    held, events = _away(tmp_path, fake)
    sender = held.sender
    assert sender is not None
    assert held.run_once() is not None
    fake.spoil = True
    assert not sender.run_once()
    assert sender.error == "mismatch" and not fake.files  # what does not read back is not left there
    now = time.time()
    assert not sender.due(now + 200) and sender.due(now + 400)
    assert not sender.run_once()
    assert not sender.due(now + 1000) and sender.due(now + 2000)
    assert [kind for kind, _ in events].count("backup_failed") == 1
    fake.spoil = False
    assert sender.run_once()
    assert fake.files


def test_nothing_in_clear_leaves(tmp_path: Path, fake: FakeStore) -> None:
    clear = tmp_path / "clear.zip"
    clear.write_bytes(b"PK settings")
    with closing(remote.open_store(_target("s3", fake))) as store, pytest.raises(remote.StoreError, match="unsealed"):
        offsite.send_verified(store, "clear.zip", clear)
    assert not fake.files
    held, _ = _away(tmp_path, fake)
    assert Scheduled(replace(held.plan, key=None), held.state_dir, held.config_path).sender is None


def test_another_address_does_not_get_the_password(tmp_path: Path) -> None:
    state = offsite.State(tmp_path)
    first = Offsite("webdav", "https://cloud.example.org/a", USER)
    state.keep_secret(first, "secret", PASSWORD)
    assert state.secret(first, "secret") == PASSWORD
    assert state.secret(replace(first, url="https://elsewhere.example.org/a"), "secret") == ""
    (tmp_path / "offsite.json").write_text('{"schema": 2, "later": true}')
    assert not state.set(failed=None) and "later" in (tmp_path / "offsite.json").read_text()


def test_a_new_machine_restores_from_the_destination(
    tmp_path: Path, fake: FakeStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    held, _ = _away(tmp_path, fake)
    sender = held.sender
    assert sender is not None and held.run_once() is not None
    held.refresh_access()
    assert sender.run_once()
    # The machine died. Windows keeps the files this process still holds open: the restore reads none of them
    shutil.rmtree(tmp_path / "state", ignore_errors=True)
    monkeypatch.setattr("lantern_bridge.twins.look", lambda *_, **__: None)
    monkeypatch.setattr("lantern_bridge.addresses.judge", _agreeing(addresses.judge))
    monkeypatch.setenv("LANTERN_BRIDGE_REMOTE_SECRET", SECRET)
    (tmp_path / "key").write_text(KEY)
    fresh = tmp_path / "new" / "config.toml"
    where = ["--from", f"{fake.url}/bucket/bridge", "--kind", "s3", "--user", KEY_ID]
    assert main(["restore", "--config", str(fresh), *where, "--key-file", str(tmp_path / "key")]) == 0
    said = capsys.readouterr().out
    assert "fetched the newest copy and the accesses" in said and "1 paired console" in said.replace(
        "consoles", "console"
    )
    restored = load(fresh)
    assert restored.backup.offsite is not None
    assert offsite.State(fresh.parent).secret(restored.backup.offsite, "secret") == SECRET  # it goes on sending


def _agreeing(judge: Any) -> Any:
    """As somebody who answers yes at the prompt: the address of this machine is agreed to."""

    def judged(found: Any, port: int, **more: Any) -> Any:
        return judge(found, port, **(more | {"agreed": LOCAL}))

    return judged


def test_the_page_sets_tries_and_forgets_the_destination(
    tmp_path: Path, fake: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("lantern_bridge.twins.look", lambda *_, **__: None)
    _, boss = _with_key(tmp_path)
    settings = tmp_path / "state" / "config.toml"
    fields = {"kind": "webdav", "url": f"{fake.url}/dav/bridge", "user": USER, "secret": PASSWORD, "keep": "3"}
    asked = _send(boss, "/offsite", **fields)
    assert "on your local network" in asked.text and "Call this address" in asked.text and PASSWORD not in asked.text
    works = _send(boss, "/offsite/trust", what="agreed", value="127.0.0.1")
    assert "takes copies, gives them back" in works.text and PASSWORD not in works.text
    plan = load(settings).backup.offsite
    assert plan is not None and (plan.agreed, plan.keep) == (LOCAL, 3) and PASSWORD not in settings.read_text()
    assert _send(boss, "/offsite/send").status_code == 303
    state, until = offsite.State(settings.parent), time.monotonic() + 20
    while not state.get("sent") and time.monotonic() < until:
        time.sleep(0.02)
    assert state.get("sent")
    assert "Last copy sent" in boss.get(PAGE).text
    assert _send(boss, "/offsite/check", key=KEY).headers["location"] == f"{PAGE}?m=copy_away_opens"
    assert _send(boss, "/offsite/check", key=age.new_key()).status_code == 400
    # another address: the password is not carried to it, and nothing that was agreed to
    moved = _send(boss, "/offsite", **(fields | {"url": f"{fake.url}/elsewhere", "secret": ""}))
    after = load(settings).backup.offsite
    assert moved.status_code == 200 and after is not None and after.agreed == ()
    assert offsite.State(settings.parent).secret(after, "secret") == ""
    assert _send(boss, "/offsite/remove").status_code == 303
    assert load(settings).backup.offsite is None and fake.files  # what is there stays there


def test_the_destination_is_the_owners_after_a_fresh_check() -> None:
    for path in ("", "/trust", "/test", "/send", "/check", "/remove"):
        full = f"{PAGE}/offsite{path}"
        assert may("owner", "POST", full) and not may("admin", "POST", full)
    for path in ("", "/trust", "/check", "/remove"):
        assert confirmed(f"{PAGE}/offsite{path}")


def test_accesses_written_again_while_they_leave_are_not_taken_for_a_bad_copy(
    tmp_path: Path, fake: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    held, _ = _away(tmp_path, fake)
    sender = held.sender
    assert sender is not None and held.refresh_access()
    access = held.directory / complete.ACCESS
    sent = offsite.send_verified

    def meanwhile(store: remote.Store, name: str, path: Path, *more: Any) -> int:
        access.write_bytes(age.INTRO + b"another")  # as `refresh_access` would, between two readings
        return sent(store, name, path, *more)

    monkeypatch.setattr(offsite, "send_verified", meanwhile)
    assert sender.run_once() and sender.error is None
    monkeypatch.setattr(offsite, "send_verified", sent)
    assert sender.due()  # the newer ones leave next


def test_a_destination_still_to_be_agreed_to_raises_no_alert(tmp_path: Path, fake: FakeStore) -> None:
    held, events = _away(tmp_path, fake)
    sender = held.sender
    assert sender is not None and held.run_once() is not None
    sender.plan = replace(sender.plan, agreed=())
    assert not sender.run_once() and sender.error == addresses.NOT_AGREED
    assert "backup_failed" not in [kind for kind, _ in events]
