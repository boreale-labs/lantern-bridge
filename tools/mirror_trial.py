# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Mirrors tried with real processes: a bridge, another bridge that mirrors it, and a machine that does only that.

    uv run python tools/mirror_trial.py [--consoles 40] [--rate 8] [--only copies,crowd,uneven,place,wrong,…]

Each part prints what it measured, and the whole ends with an error when something is not as it has to be. The consoles
are `curl` processes of this machine, each held to `--rate` MB/s: figures say who sends what, and how long things take,
not how fast a machine is. `full` needs the right to mount a small disk (root).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Any

import httpx
from fleet_bench import OPERATOR, PASSWORD, free_port
from lantern.client import LanternClient
from lantern.signatures import DeviceKey
from lantern.uid import new_uid
from tls_front import Front

from lantern_bridge.app import make_app
from lantern_bridge.config import CachePlan, Config, FolderSource, LanternSource, Source

MB = 1_000_000
GAMES, SIZE, CONSOLES = 4, 48 * MB, 40
PARTS = ("copies", "crowd", "uneven", "place", "wrong", "slow", "changed", "revoked", "down", "passes", "full")


def until(done: Callable[[], Any], most: float, what: str) -> float:
    """Waits for something, and says how long it took."""
    began = time.monotonic()
    while not done():
        if time.monotonic() - began > most:
            raise RuntimeError(f"{what}: not after {most:.0f} s")
        time.sleep(0.1)
    return time.monotonic() - began


class Machine:
    """A process of the trial, its folder and its address."""

    def __init__(self, folder: Path, name: str) -> None:
        self.name, self.folder, self.port = name, folder / name, free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.folder.mkdir(parents=True)
        self.process: subprocess.Popen[bytes] | None = None
        self.command: list[str] = []

    def start(self, *command: str) -> None:
        self.command = list(command) or self.command
        with (self.folder / "log").open("ab") as log:
            program = [sys.executable, "-m", "lantern_bridge", *self.command, "--port", str(self.port)]
            self.process = subprocess.Popen(program, stdout=log, stderr=subprocess.STDOUT)
        until(self.answers, 30, f"{self.name} starts")

    def answers(self) -> bool:
        try:
            return httpx.get(self.base + "/healthz", timeout=2).status_code in (200, 503)
        except httpx.HTTPError:
            return False

    def kill(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            self.process = None

    def log(self) -> str:
        return (self.folder / "log").read_text("utf-8")


class Bridge(Machine):
    def __init__(self, folder: Path, name: str, *more: Source, kept: bool = True) -> None:
        super().__init__(folder, name)
        games = self.folder / "games"
        games.mkdir()
        self.path = self.folder / "config.toml"
        config = Config(
            uid=new_uid(),
            name=name,
            atlas=False,
            announce=False,
            update_check=False,
            sources=[FolderSource("games", games), *more],
            cache=CachePlan(enabled=kept),
            trusted_proxies=["127.0.0.0/8"],  # the front with a certificate, for the passes
            networks={"127.0.0.0/8": "Here"},  # the consoles and the mirrors of the trial are next to each other
        )
        self.path.write_text(config.to_toml(), encoding="utf-8")
        app = make_app(config, self.folder, run=False)
        store = app.state.admin
        if store.create(store.setup_code() or "", OPERATOR, PASSWORD) is not None:
            raise RuntimeError("the operator could not be made")
        accounts = app.state.accounts
        accounts.create_user("players", ["library"])
        self.tokens = [accounts.issue("players", f"Console {n}", ["library"])[0] for n in range(CONSOLES)]
        self.token = self.tokens[0]
        self.key = DeviceKey.generate()  # of the console that has a pass
        self.keyed = "keyed-" + new_uid()
        accounts.add_token(self.keyed, "players", "Keyed", ["library"], key=self.key.public)
        app.state.runtime.stop()
        accounts.close()
        app.state.webhooks.close()
        app.state.cache.close()

    def serve(self) -> None:
        self.start("serve", "--config", str(self.path))
        self.web = httpx.Client(base_url=self.base, timeout=20)
        self.web.post("/admin/login", data={"name": OPERATOR, "password": PASSWORD})

    def send(self, path: str, **fields: str) -> httpx.Response:
        csrf = re.search(r'name="csrf" value="([^"]+)"', self.web.get("/admin/sources").text)
        if csrf is None:
            raise RuntimeError("the operator is not signed in")
        return self.web.post(f"/admin{path}", data={"csrf": csrf[1], **fields})

    def invite(self) -> str:
        command = [sys.executable, "-m", "lantern_bridge", "invite", "--config", str(self.path), "--user", "mirrors"]
        said = subprocess.run(command, capture_output=True, text=True, check=True).stdout
        found = re.search(r"\b[A-Z0-9]{4}(?:-[A-Z0-9]{4}){3,}\b", said)
        if found is None:
            raise RuntimeError(f"no code in {said!r}")
        return found[0]

    def api(self, path: str, console: int = 0) -> httpx.Response:
        who = {"Authorization": "Bearer " + self.tokens[console % CONSOLES]}
        return httpx.get(self.base + "/api/lantern/v1" + path, headers=who, timeout=20)

    def apps(self) -> dict[str, dict[str, Any]]:
        answer = self.api("/apps")
        return {a["name"]: a for a in answer.json()["items"]} if answer.status_code == 200 else {}

    def grant(self, app: dict[str, Any], console: int = 0) -> dict[str, Any]:
        answer = self.api(f"/grants/sha256/{app['sha256']}", console)
        return dict(answer.json()) if answer.status_code == 200 else {}

    def named(self, app: dict[str, Any], console: int = 0) -> list[str]:
        """The addresses a console is given for this game, the best first."""
        return [s["url"].partition("/api/")[0] for s in self.grant(app, console).get("sources", [])]

    def accept(self, *, most: float = 30) -> float:
        """Accepts every mirror that asks; how long until one did."""
        asked = re.compile(r'action="/admin/mirrors/([^/"]+)/accept".*?name="url" value="([^"]+)"', re.DOTALL)
        waiting: list[tuple[str, str]] = []

        def look() -> bool:
            waiting[:] = asked.findall(self.web.get("/admin/mirrors?fragment=1").text)
            return bool(waiting)

        took = until(look, most, "a mirror asks to be accepted")
        for device, url in waiting:
            if self.send(f"/mirrors/{device}/accept", url=url).status_code != 303:
                raise RuntimeError("the mirror could not be accepted")
        return took

    def device(self, name: str) -> str:
        """The id of an accepted mirror, as the page gives it."""
        found = re.search(
            rf'/admin/mirrors/([^/"]+)/(?:pause|resume).{{0,400}}?aria-label="[^"]*: {name}"', self.page(), re.DOTALL
        )
        if found is None:
            raise RuntimeError(f"{name} is not on the page of the mirrors")
        return found[1]

    def plan(self, name: str, mbps: int, *places: str) -> None:
        fields = {f"place-{n}": place for n, place in enumerate(places)}
        if self.send(f"/mirrors/{self.device(name)}/plan", mbps=str(mbps), **fields).status_code != 303:
            raise RuntimeError("the line of the mirror could not be said")

    def page(self) -> str:
        return self.web.get("/admin/mirrors?fragment=1").text


def curl(url: str, header: str, rate: float = 0) -> subprocess.Popen[str]:
    """A console: what it got, and the hash of it, are read at its end."""
    held = ["--limit-rate", str(int(rate * MB))] if rate else []
    script = 'curl -sS -f --noproxy "*" "$@" | sha256sum'
    command = ["bash", "-o", "pipefail", "-c", script, "curl", *held, "-H", header, url]
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)


def right(console: subprocess.Popen[str], app: dict[str, Any]) -> bool:
    out, _ = console.communicate(timeout=120)
    return console.returncode == 0 and out.split()[0] == app["sha256"]


class Trial:
    def __init__(self, folder: Path, consoles: int, rate: float) -> None:
        self.folder, self.consoles, self.rate = folder, consoles, rate
        self.home = Bridge(folder, "home")
        for n in range(GAMES):
            data = os.urandom(SIZE)
            (self.home.folder / "games" / f"Game {n} [01000000000{n}0000][v0].nsp").write_bytes(data)
        self.home.serve()
        until(lambda: len(self.home.apps()) == GAMES, 60, "the games are hashed")
        self.apps = self.home.apps()
        self.far = Bridge(folder, "far", LanternSource("home", self.home.base + "/"))
        self.lone = Machine(folder, "lone")

    def say(self, part: str, **figures: object) -> None:
        print(f"{part:8}", "  ".join(f"{k.replace('_', ' ')}: {v}" for k, v in figures.items()), flush=True)

    def need(self, true: object, what: str) -> None:
        if not true:
            raise RuntimeError(what)

    # -- the parts -----------------------------------------------------------------------------------------------

    def copies(self) -> None:
        """From two machines that ask to consoles sent to them."""
        for app in self.apps.values():  # they are hot: a console asked for each
            console = curl(self.home.base + app["file"], f"Authorization: Bearer {self.home.token}")
            self.need(right(console, app), "a console has the game from the bridge")
        self.far.serve()
        self.far.send("/config/sources/home/connect", invitation=self.home.invite())
        until(lambda: "Connected to home" in self.far.web.get("/admin/sources").text, 20, "the bridge is let in")
        self.far.send("/config/sources/home/mirror", mirror=self.far.base)
        asks = self.home.accept()
        began = time.monotonic()
        self.lone.start(
            *("mirror", "--bridge", self.home.base, "--url", self.lone.base, "--invitation", self.home.invite()),
            *("--state", str(self.lone.folder / "state"), "--name", "Lone"),
        )
        self.home.accept()
        both = {self.far.base, self.lone.base}
        until(lambda: all(set(self.home.named(a)) == both for a in self.apps.values()), 90, "both mirrors are named")
        took = time.monotonic() - began
        self.say("copies", asked_after=f"{asks:.1f} s", copied_and_named_after=f"{took:.1f} s", games=GAMES)

    def crowd(self) -> None:
        """Many consoles at once, each at the first address it is given."""
        app = self.apps["Game 0"]
        sent: Counter[str] = Counter()
        waiting = []
        began = time.monotonic()
        for n in range(self.consoles):
            answer = self.home.grant(app, n)
            url = answer["sources"][0]["url"]
            sent[url.partition("/api/")[0]] += 1
            waiting.append(curl(url, f"Lantern-Grant: {answer['grant']}", self.rate))
        good = sum(right(one, app) for one in waiting)
        took = time.monotonic() - began
        self.need(good == self.consoles, f"{good} of {self.consoles} consoles have the right file")
        self.say(
            "crowd",
            consoles=self.consoles,
            whole_and_right=good,
            bridge=sent[self.home.base],
            far=sent[self.far.base],
            lone=sent[self.lone.base],
            took=f"{took:.1f} s",
        )

    def uneven(self) -> None:
        """Consoles that all ask at once, for two mirrors whose lines have three and one shares left."""
        app = self.apps["Game 3"]
        self.home.plan("far", 15_000)
        self.home.plan("Lone", 5_000)
        first = Counter(self.home.named(app, n)[0] for n in range(CONSOLES))
        self.home.plan("far", 0)
        self.home.plan("Lone", 0)
        far = first[self.far.base]
        self.need(0.55 * CONSOLES <= far < CONSOLES, f"{far} of {CONSOLES} consoles went to three quarters of the room")
        self.say("uneven", consoles=CONSOLES, far=far, lone=first[self.lone.base], room="3 to 1")

    def place(self) -> None:
        """A network that has its own mirror: only that one is named, then the bridge alone when it stops."""
        app = self.apps["Game 0"]
        self.home.plan("Lone", 0, "Here")
        self.need(self.home.named(app) == [self.lone.base], "only the mirror of the network is named")
        self.home.send(f"/mirrors/{self.home.device('Lone')}/pause")
        self.need(self.home.named(app) == [self.far.base], "a mirror that is paused leaves its network to the others")
        url = f"{self.lone.base}/api/mirror"
        self.home.send(f"/mirrors/{self.home.device('Lone')}/resume", url=url)
        self.home.plan("Lone", 0)
        until(lambda: len(self.home.named(app)) == 2, 60, "both are named again")
        self.say("place", named="its own only", paused="the others")

    def wrong(self) -> None:
        """A mirror whose disk gives something else: left out at the first look, then back once it copied all again."""
        app = self.apps["Game 0"]
        copies = [
            f for f in (self.lone.folder / "state" / "cache").rglob("*") if f.is_file() and f.stat().st_size == SIZE
        ]
        self.need(len(copies) == GAMES, f"{len(copies)} copies are there")
        for one in copies:
            with one.open("r+b") as file:
                file.write(bytes(SIZE))
        self.home.kill()
        began = time.monotonic()
        self.home.serve()  # it looks at every mirror as it starts
        until(lambda: "left out" in self.home.page(), 90, "the mirror is left out")
        out = time.monotonic() - began
        self.need(self.lone.base not in self.home.named(app), "no console is sent there")
        began = time.monotonic()
        self.home.send(f"/mirrors/{self.home.device('Lone')}/again")
        until(lambda: all(self.lone.base in self.home.named(a) for a in self.apps.values()), 240, "it is named again")
        grant = self.home.grant(app)
        url = next(s["url"] for s in grant["sources"] if s["url"].startswith(self.lone.base))
        self.need(right(curl(url, f"Lantern-Grant: {grant['grant']}"), app), "its new copies are right")
        self.say("wrong", left_out_after=f"{out:.1f} s", back_after=f"{time.monotonic() - began:.1f} s")

    def slow(self) -> None:
        """A mirror whose line is full is named last, then as before."""
        app = self.apps["Game 1"]
        self.lone.kill()
        self.lone.start(*self.lone.command, "--line", str(int(self.rate * 8 * 2)))  # two consoles fill it
        until(lambda: self.lone.base in self.home.named(app), 90, "the mirror is back")
        grant = self.home.grant(app)
        url = next(s["url"] for s in grant["sources"] if s["url"].startswith(self.lone.base))
        busy = []

        def last() -> bool:
            busy[:] = [one for one in busy if one.poll() is None]
            while len(busy) < 4:
                busy.append(curl(url, f"Lantern-Grant: {grant['grant']}", self.rate))
            loads = {s["url"].partition("/api/")[0]: s["load"] for s in self.home.grant(app)["sources"]}
            return loads.get(self.lone.base) == "high" and self.home.named(app)[-1] == self.lone.base

        full = until(last, 90, "the full mirror is named last")
        for one in busy:
            one.kill()
        self.say("slow", named_last_after=f"{full:.1f} s", still_named=True)

    def changed(self) -> None:
        """A file replaced at the source leaves the mirrors, and the new one comes once somebody asks for it."""
        old = self.apps["Game 2"]
        grant = self.home.grant(old)
        path = next((self.home.folder / "games").glob("Game 2*"))
        data = os.urandom(SIZE)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        new = sha256(data).hexdigest()
        seen = until(lambda: self.home.apps().get("Game 2", {}).get("sha256") == new, 60, "the bridge sees it")

        def gone(at: str) -> bool:
            url = f"{at}/api/mirror/v1/blobs/sha256/{old['sha256']}"
            return httpx.head(url, headers={"Lantern-Grant": grant["grant"]}).status_code == 404

        took = max(until(lambda at=at: gone(at), 90, "the old file is gone") for at in (self.far.base, self.lone.base))
        self.apps = self.home.apps()
        app = self.apps["Game 2"]
        curl(self.home.base + app["file"], f"Authorization: Bearer {self.home.token}").communicate()
        until(lambda: len(self.home.named(app)) == 2, 150, "the new file is copied")
        self.say("changed", seen_after=f"{seen:.1f} s", old_gone_from_the_mirrors_after=f"{took:.1f} s")

    def revoked(self) -> None:
        """A mirror that is not let in any more is named to nobody at once, and erases what it had."""
        device = self.home.device("Lone")
        began = time.monotonic()
        command = [sys.executable, "-m", "lantern_bridge", "device", "revoke", device]
        subprocess.run([*command, "--config", str(self.home.path)], check=True, capture_output=True)
        app = self.apps["Game 0"]
        named = until(lambda: self.lone.base not in self.home.named(app), 20, "it is named no more")
        copies = self.lone.folder / "state" / "cache"
        until(lambda: not any(f.stat().st_size for f in copies.rglob("*") if f.is_file()), 90, "its copies are erased")
        self.say(
            "revoked", named_no_more_after=f"{named:.1f} s", copies_erased_after=f"{time.monotonic() - began:.1f} s"
        )

    def down(self) -> None:
        """The bridge is cut: what goes on goes on, and a mirror that starts again still serves who has a grant."""
        app = self.apps["Game 0"]
        grant = self.home.grant(app)
        url = next(s["url"] for s in grant["sources"] if s["url"].startswith(self.far.base))
        consoles = [curl(url, f"Lantern-Grant: {grant['grant']}", self.rate) for _ in range(8)]
        time.sleep(1)
        self.home.kill()
        self.need(all(right(one, app) for one in consoles), "the downloads end while the bridge is down")
        self.far.kill()
        began = time.monotonic()
        self.far.start()
        again = until(lambda: right(curl(url, f"Lantern-Grant: {grant['grant']}"), app), 30, "it serves again")
        self.need(httpx.head(url).status_code == 403, "nobody has a file without a grant")
        self.home.serve()
        until(lambda: self.far.base in self.home.named(self.home.apps().get("Game 0", app)), 120, "it is named again")
        self.say(
            "down",
            downloads_that_went_on=len(consoles),
            mirror_started_again_serves_after=f"{again:.1f} s",
            named_again_after=f"{time.monotonic() - began:.1f} s",
        )

    def passes(self) -> None:
        """With https at both ends, a console that has a pass starts a download while the bridge is down, also at a
        mirror that has just started again; once revoked, it has nothing as soon as the bridge is back."""
        safe, fronts = Machine(self.folder, "safe"), []
        try:
            home = Front(self.folder / "front-home", free_port(), self.home.port)
            fronts.append(home)
            front = Front(self.folder / "front-safe", free_port(), safe.port)
            fronts.append(front)
            safe.start(
                *("mirror", "--bridge", home.base, "--bridge-spki", home.spki, "--invitation", self.home.invite()),
                *("--url", front.base, "--spki", front.spki, "--state", str(safe.folder / "state"), "--name", "Safe"),
            )
            self.home.accept()
            until(lambda: front.base in self.home.named(self.home.apps()["Game 1"]), 120, "it is named")
            client: LanternClient = LanternClient(
                home.base + "/", token=self.home.keyed, key=self.home.key, platform="switch", pin=home.spki
            )

            def given() -> bool:
                nonlocal kept
                kept = client.permit(None)
                return kept is not None and bool(kept.mirrors)

            kept = None
            took = until(given, 90, "a pass names the mirror")
            app = next(a for a in client.apps().items if a.name == "Game 1")
            self.home.kill()
            began = time.monotonic()
            to = client.download_without_server(app, self.folder / "taken", kept)
            alone = time.monotonic() - began
            self.need(sha256(to.read_bytes()).hexdigest() == app.sha256, "the game is right")
            to.unlink()
            safe.kill()
            safe.start()
            client.download_without_server(app, to, kept).unlink()

            command = [sys.executable, "-m", "lantern_bridge", "device", "list", "--config", str(self.home.path)]
            listed = subprocess.run(command, check=True, capture_output=True, text=True).stdout
            device = next(line.split()[0] for line in listed.splitlines() if "Keyed" in line)
            command[4:5] = ["revoke", device]
            subprocess.run(command, check=True, capture_output=True)
            client.download_without_server(app, to, kept).unlink()  # the mirror cannot know it yet
            self.home.serve()
            began = time.monotonic()

            def refused() -> bool:
                url = f"{front.base}/api/mirror/v1/blobs/sha256/{app.sha256}"
                proof = kept.headers(self.home.key, app.sha256, "HEAD", url, "0" * 64)
                return httpx.head(url, headers=proof, verify=front.trusted).status_code == 403

            out = until(refused, 120, "the console that was revoked has nothing")
            self.need("Traceback" not in safe.log(), "nothing broke")
            self.say(
                "passes", pass_names_it_after=f"{took:.1f} s", alone=f"{alone:.1f} s", revoked_refused=f"{out:.1f} s"
            )
        finally:
            safe.kill()
            for one in fronts:
                one.close()

    def full(self) -> None:
        """A mirror on a disk too small for everything holds what fits, and says so."""
        small = self.folder / "small"
        small.mkdir()
        subprocess.run(["mount", "-t", "tmpfs", "-o", f"size={SIZE * 5 // 2}", "tmpfs", str(small)], check=True)
        tiny = Machine(self.folder, "tiny")
        try:
            tiny.start(
                *("mirror", "--bridge", self.home.base, "--url", tiny.base, "--invitation", self.home.invite()),
                *("--state", str(tiny.folder / "state"), "--folder", str(small), "--name", "Tiny"),
            )
            self.home.accept()

            def holding() -> int:
                return sum(tiny.base in self.home.named(a) for a in self.home.apps().values())

            until(lambda: holding() == 2, 90, "it holds what fits")
            (small / "somebody else").write_bytes(bytes(SIZE // 4))  # what was free is taken by something else
            time.sleep(15)
            held, free = holding(), shutil.disk_usage(small).free
            app = next(a for a in self.home.apps().values() if tiny.base in self.home.named(a))
            grant = self.home.grant(app)
            url = next(s["url"] for s in grant["sources"] if s["url"].startswith(tiny.base))
            self.need(right(curl(url, f"Lantern-Grant: {grant['grant']}"), app), "what it holds is right")
            self.need("Traceback" not in tiny.log(), "nothing broke")
            self.say("full", games_wanted=GAMES, games_held=held, left_free=f"{free // MB} MB")
        finally:
            tiny.kill()
            subprocess.run(["umount", str(small)], check=False)

    def close(self) -> None:
        for one in (self.home, self.far, self.lone):
            one.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--consoles", type=int, default=40)
    parser.add_argument("--rate", type=float, default=8, help="MB/s of each console")
    parser.add_argument("--only", default=",".join(PARTS))
    parser.add_argument("--folder", default=None, help="where the bridges live meanwhile")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    work = Path(tempfile.mkdtemp(prefix="lantern-mirrors-", dir=args.folder))
    trial = Trial(work, args.consoles, args.rate)
    try:
        trial.copies()
        for part in args.only.split(","):
            if part != "copies":
                getattr(trial, part)()
        for one in (trial.home, trial.far, trial.lone):
            if one.folder.joinpath("log").exists() and "Traceback" in one.log():
                raise RuntimeError(f"{one.name} broke:\n" + one.log()[-3000:])
        return 0
    except RuntimeError as error:
        print(f"NOT AS IT HAS TO BE: {error}", file=sys.stderr)
        for one in (trial.home, trial.far, trial.lone):
            if (one.folder / "log").exists():
                print(f"--- {one.name}\n" + one.log()[-1500:], file=sys.stderr)
        return 1
    finally:
        trial.close()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
