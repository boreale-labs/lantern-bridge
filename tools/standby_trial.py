# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The standby tried with real processes: a bridge that dies, another one that takes over, and the first that comes back.

    uv run python tools/standby_trial.py

Each part prints how long it took, and the whole ends with an error when something is not as it has to be.
"""

from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

import httpx
from fleet_bench import OPERATOR, PASSWORD, free_port
from mirror_trial import Bridge, until

from lantern_bridge import age
from lantern_bridge.config import BackupPlan, LanternSource, load, save

HERE = "/admin/standby"


def need(true: object, what: str) -> None:
    if not true:
        raise RuntimeError(what)


def page(bridge: Bridge) -> str:
    return bridge.web.get(HERE + "?fragment=1").text


def signed_in(base: str, at: str = "/admin/accounts") -> tuple[httpx.Client, str]:
    web = httpx.Client(base_url=base, timeout=20)
    web.post("/admin/login", data={"name": OPERATOR, "password": PASSWORD})
    csrf = re.search(r'name="csrf" value="([^"]+)"', web.get(at).text)
    need(csrf, "the operator signs in with the same password")
    return web, csrf[1] if csrf else ""


def trial(folder: Path, running: list[Bridge]) -> None:
    key = age._bech32(age._PRIVATE, bytes(range(32))).upper()  # of this trial only
    attic = Bridge(folder, "attic")
    running.append(attic)
    attic.serve()
    home = Bridge(folder, "home", LanternSource("attic", attic.base + "/", copies="light"))
    running.append(home)
    config = load(home.path)
    config.backup = BackupPlan(True, key=age.public_of(key))
    save(home.path, config)
    home.serve()
    home.send("/config/sources/attic/connect", invitation=attic.invite())
    found: list[str] = []

    def asked() -> bool:
        found[:] = re.findall(rf'action="{HERE}/held/([^/"]+)/accept"', page(attic))
        return bool(found)

    until(asked, 90, "the bridge asks to leave its copies")
    device = found[0]
    attic.send(f"/standby/held/{device}/accept")
    took = until(lambda: f"{HERE}/take/{device}" in page(attic), 90, "a copy is there")
    print(f"copies    the first one, after: {took:.1f} s", flush=True)

    home.kill()
    port = free_port()
    form = {"key": key, "port": str(port)}
    need(attic.send(f"/standby/take/{device}", **form).status_code == 400, "it is not taken for dead at once")
    answer = attic.send(f"/standby/take/{device}", insist="on", **form)
    need(answer.status_code == 303, "its place is taken")
    there, who = f"http://127.0.0.1:{port}", {"Authorization": "Bearer " + home.token}

    def serves(base: str) -> bool:
        try:
            return httpx.get(base + "/api/lantern/v1/apps", headers=who, timeout=5).status_code == 200
        except httpx.HTTPError:
            return False

    took = until(lambda: serves(there), 60, "a console finds its library again")
    print(f"taken     a console is let in with its own token, after: {took:.1f} s", flush=True)
    web, csrf = signed_in(there)
    web.post("/admin/accounts", data={"csrf": csrf, "name": "newcomer", "preset": "guest"})
    need("newcomer" in web.get("/admin/accounts").text, "an account is made on the stand-in")

    home.start()
    home.web, csrf = signed_in(home.base, HERE)
    need(not serves(home.base) and "Another machine took the place" in page(home), "the old one stays closed")
    need(serves(there), "the stand-in goes on")
    need(home.web.post(HERE + "/back", data={"csrf": csrf, "key": key}).status_code == 303, "it asks for its place")
    took = until(lambda: serves(home.base), 180, "it is back")
    need("newcomer" in signed_in(home.base)[0].get("/admin/accounts").text, "what was done meanwhile is there")
    until(lambda: not serves(there), 90, "the stand-in stops")
    print(f"back      with what was done meanwhile, after: {took:.1f} s", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        started: list[Bridge] = []
        try:
            trial(Path(directory), started)
        except RuntimeError as error:
            for log in sorted(Path(directory).glob("*/log")):
                print(f"--- {log.parent.name}\n{log.read_text('utf-8')[-3000:]}")
            sys.exit(f"standby trial: {error}")
        finally:
            for bridge in started:  # what runs in its place ends with it
                bridge.kill()
