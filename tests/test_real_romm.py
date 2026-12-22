# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The RomM source against a real RomM: the project's own image, started here on a library of made-up files.

`fake_romm.py` says what a RomM answered the day it was written; this says whether that still holds, in the oldest
version the bridge is meant for and in the newest. It needs Docker, takes a few minutes, and is run by hand or every
night (`.github/workflows/romm.yml`):

    ROMM_IMAGE=ghcr.io/rommapp/romm:latest-slim uv run pytest -m romm -v

The tests share one server and are in order: the last ones change its library.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from lantern_bridge.config import Config, RommSource
from lantern_bridge.runtime import Runtime
from lantern_bridge.sources import romm
from lantern_bridge.sources.romm import Romm
from lantern_bridge.sources.tinfoil import LeftOut, UpstreamError
from test_nup import make_nup

real = pytest.mark.romm

IMAGE = os.environ.get("ROMM_IMAGE", "")
#: MariaDB 11, from Google's mirror: Docker Hub limits the pulls of a shared address. Raised by hand.
DATABASE = "mirror.gcr.io/library/mariadb@sha256:2b25eed044d8a905fc485627cd479a424b44561ae5f5a39b63cc3e89edbb20d8"
WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "romm.yml"

FROST = "roms/switch/Frost Garden/Frost Garden [0100ABCD00010000][v0].nsp"
UPDATE = "roms/switch/Frost Garden/Frost Garden [0100ABCD00010800][v65536].nsp"
MOSS = "roms/switch/Moss Walk #1 & 100% [0100ABCD00020000][v0].xci"
CINDER = "roms/switch-2/Cinder Harbor [0400ABCD00070000][v0].nsp"
LIBRARY = {FROST: b"frost" * 400, UPDATE: b"update" * 300, MOSS: b"moss" * 500, CINDER: b"cinder" * 200}
#: What only its header names: it joins the library once that is read.
DUMP = "roms/switch-2/Amber Lake/dump.nup"
NUP = make_nup([(0x0400ABCD00080000, 0, 0), (0x0400ABCD00080800, 1, 65536)], name="Amber Lake")
OTHERS = {
    DUMP: NUP,
    "roms/switch/Broken.nup": b"b" * 200,
    "roms/switch/Reef/Reef.nup.001": b"r" * 9,
    "roms/switch/Reef/Reef.nup.002": b"r" * 3,
    "roms/switch/Paper Comet.nsp": b"p" * 7,
    "roms/switch/Tide/Tide [0100ABCD00050000][v0].nsp.00": b"t" * 10,
    "roms/switch/Tide/Tide [0100ABCD00050000][v0].nsp.01": b"t" * 4,
    "roms/switch/Tool [0100ABCD00040000].zip": b"z",
    "roms/switch/Tool.nro": b"n",
    "roms/snes/Old Game [0100ABCD00090000].nsp": b"x",
}
LEFT_OUT = [
    LeftOut("roms/switch/Reef/Reef.nup", 12, "parts"),
    LeftOut("roms/switch/Tide/Tide [0100ABCD00050000][v0].nsp", 14, "parts"),
    LeftOut("roms/switch/Tool [0100ABCD00040000].zip", 1, "archive"),
    LeftOut("roms/switch/Tool.nro", 1, "homebrew"),
]
#: RomM scans at the start of every minute here; a slow runner may miss one.
SCANNED = 240.0


def _docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if check and done.returncode:
        pytest.fail(f"docker {args[0]}: {done.stderr.strip()}")
    return done.stdout + ("" if check else done.stderr)


def _until(ready: Callable[[], bool], seconds: float, what: str) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > deadline:
            pytest.fail(f"{what}: not in {seconds:.0f} s")
        time.sleep(1)


@dataclass
class Server:
    """A running RomM, its library on the disk, and its administrator."""

    url: str
    library: Path
    admin: httpx.Client

    def put(self, path: str, data: bytes, *, days_ago: int = 0) -> None:
        file = self.library / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        when = time.time() - days_ago * 86400
        os.utime(file, (when, when))

    def post(self, path: str, body: dict[str, Any]) -> Any:
        # No cookie: with one, RomM wants its CSRF token too
        self.admin.cookies.clear()
        reply = self.admin.post(f"{self.url}api/{path}", json=body)
        assert reply.is_success, f"{path}: {reply.status_code} {reply.text[:300]}"
        return reply.json()

    def token(self, *rights: str) -> str:
        made = self.post("client-tokens", {"name": f"bridge {secrets.token_hex(4)}", "scopes": list(rights)})
        return str(made["raw_token"])

    def shop(self, *rights: str) -> Romm:
        return Romm(self.url, token=self.token(*(rights or ("roms.read", "platforms.read"))))


def _answers(url: str) -> bool:
    try:
        return httpx.get(f"{url}api/heartbeat", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    if not IMAGE:
        pytest.fail("name the image to try in ROMM_IMAGE")
    library = tmp_path_factory.mktemp("library")
    library.chmod(0o755)  # RomM runs as another user
    name, password = f"bridge-romm-{secrets.token_hex(4)}", secrets.token_hex(16)
    database = f"{name}-db"
    names = {"MARIADB_DATABASE": "romm", "MARIADB_USER": "romm", "MARIADB_PASSWORD": password}
    settings = {
        "DB_HOST": database,
        "DB_NAME": "romm",
        "DB_USER": "romm",
        "DB_PASSWD": password,
        "ROMM_AUTH_SECRET_KEY": secrets.token_hex(32),
        "IPV4_ONLY": "true",
        # The API starts a scan only since 5.5: the planned scan does in every version
        "ENABLE_SCHEDULED_RESCAN": "true",
        "SCHEDULED_RESCAN_CRON": "* * * * *",
    }

    def env(values: dict[str, str]) -> list[str]:
        return [part for key, value in values.items() for part in ("--env", f"{key}={value}")]

    with httpx.Client(auth=("keeper", password), timeout=30) as admin:
        found = Server("", library, admin)
        for path, data in {**LIBRARY, **OTHERS}.items():
            found.put(path, data, days_ago=20)
        _docker("network", "create", name)
        try:
            _docker(
                *("run", "--detach", "--name", database, "--network", name, "--tmpfs", "/var/lib/mysql"),
                *env({**names, "MARIADB_RANDOM_ROOT_PASSWORD": "1"}),
                DATABASE,
            )
            # RomM stops for good when its database is not there yet
            check = ("exec", database, "healthcheck.sh", "--connect", "--innodb_initialized")
            _until(
                lambda: subprocess.run(["docker", *check], capture_output=True, check=False).returncode == 0,
                90,
                "MariaDB",
            )
            _docker(
                *("run", "--detach", "--name", name, "--network", name, "--publish", "127.0.0.1::8080"),
                *("--volume", f"{library}:/romm/library:ro", *env(settings), IMAGE),
            )
            found.url = f"http://{_docker('port', name, '8080/tcp').split()[0]}/"
            _until(lambda: _answers(found.url), 180, "RomM")
            user = {"username": "keeper", "password": password, "email": "keeper@example.org", "role": "admin"}
            found.post("users", user)
            shop = found.shop()
            _until(lambda: len(list(shop.scan())) == len(LIBRARY), SCANNED, "the first scan")
            yield found
        finally:
            print(_docker("logs", "--tail", "60", name, check=False))  # shown by pytest when a test fails
            _docker("rm", "--force", "--volumes", name, database, check=False)
            _docker("network", "rm", name, check=False)


def test_the_oldest_version_tried_at_night_is_the_oldest_supported() -> None:
    assert f"romm:{Romm.oldest}-slim@sha256:" in WORKFLOW.read_text(encoding="utf-8")


@real
def test_the_files_are_listed_and_the_others_left_out(server: Server) -> None:
    shop = server.shop()
    found = {e.path: e.size for e in shop.scan()}
    assert found == {path: len(data) for path, data in LIBRARY.items()}
    assert shop.left_out == LEFT_OUT
    # their header may still say
    assert {e.path for e in shop.unnamed} == {"roms/switch/Paper Comet.nsp", "roms/switch/Broken.nup", DUMP}
    assert shop.version not in (None, "?") and shop.outdated is False
    assert all(e.mtime_ns > 0 for e in shop.scan())


@real
def test_the_list_is_the_same_page_after_page(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    whole = list(server.shop().scan())
    monkeypatch.setattr(romm, "PAGE", 2)
    assert list(server.shop().scan()) == whole


@real
def test_a_wrong_token_and_a_missing_right_are_told_apart(server: Server) -> None:
    for token in ("rmm_" + "0" * 64, None):
        with pytest.raises(UpstreamError, match="token"):
            list(Romm(server.url, token=token).scan())
    for right in ("roms.read", "platforms.read"):
        with pytest.raises(UpstreamError, match="lacks a right"):
            list(server.shop(right).scan())


@real
def test_the_number_of_a_file_decides_and_the_answer_names_it(server: Server) -> None:
    """What `Romm.check` stands on: the name in the address is not looked at, and the answer says the true one."""
    shop = server.shop()
    address = shop.address(MOSS).rpartition("/")[0] + "/another.nsp"
    reply = httpx.get(address, headers=shop.headers(Range="bytes=5-14"))
    assert reply.status_code == 206 and reply.content == LIBRARY[MOSS][5:15]
    shop.check(MOSS, reply)
    with pytest.raises(UpstreamError, match="another file"):
        shop.check(FROST, reply)
    assert httpx.get(address).status_code in (401, 403)  # not without the token


@real
def test_the_bridge_hashes_and_relays_every_file(server: Server, tmp_path: Path) -> None:
    config = Config(uid=new_uid(), sources=[RommSource("romm", server.url, token_env="ROMM_TOKEN")], atlas=False)
    runtime = Runtime(config, tmp_path / "state", MemoryLibrary())
    known = runtime.shops["romm"].known
    runtime.shops["romm"] = shop = server.shop()
    shop.known = known
    try:
        runtime.cycle()
        assert runtime.read_headers("romm") == 1
        runtime.rescan()
        runtime.cycle()
        while runtime.hash_remote("romm"):
            pass
        assert {row.sha256 for row in runtime.index.hashed()} == {
            hashlib.sha256(data).hexdigest() for data in (*LIBRARY.values(), NUP)
        }
        runtime.cycle()
        [app] = [a for a in runtime.projection.library.apps() if a.format == "nup"]
        assert (app.name, app.requires, app.size) == ("Amber Lake", ["sd-launcher"], len(NUP))
        why = {x.path: (x.why, x.detail) for x in runtime.stats.left_out["romm"]}
        assert why["roms/switch/Broken.nup"] == ("nup", "not a NUP (version 1) file") and DUMP not in why
        for path, data in {**LIBRARY, DUMP: NUP}.items():
            assert b"".join(shop.stream(path)) == data
            assert b"".join(shop.stream(path, 7, 100)) == data[7:107]
    finally:
        runtime.close()


@real
def test_a_scan_shows_what_left_the_disk_and_what_was_replaced(server: Server) -> None:
    shop = server.shop()
    before = {e.path: e.mtime_ns for e in shop.scan()}
    (server.library / CINDER).unlink()
    server.put(FROST, b"tsorf" * 400, days_ago=5)  # the same size: only its date tells
    server.put(UPDATE, b"longer" * 500, days_ago=5)

    gone = LeftOut(CINDER, len(LIBRARY[CINDER]), "missing")
    _until(lambda: CINDER not in {e.path for e in shop.scan()} and gone in shop.left_out, SCANNED, "a file gone")

    def seen() -> bool:
        now = {e.path: e for e in shop.scan()}
        return now[FROST].mtime_ns != before[FROST] and now[UPDATE].size == 3000

    _until(seen, SCANNED, "a file replaced")
    assert b"".join(shop.stream(FROST)) == b"tsorf" * 400
    assert b"".join(shop.stream(UPDATE)) == b"longer" * 500
