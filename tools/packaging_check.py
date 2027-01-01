"""Tries one of packaging/'s catalog entries: the catalog's own check, when it has one, then the app as that catalog
would run it (.github/workflows/packaging.yml).

    python3 tools/packaging_check.py <target> [--image IMAGE] [--catalog DIR]

`--image` is the bridge to run (default: lantern-bridge:ci, built from this checkout); `--catalog` is a checkout of the
catalog's repository, whose own check is then run on a copy of the entry. Needs Docker, and root or passwordless sudo
to give a folder the owner a catalog would give it.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
import xml.etree.ElementTree as ET  # our own two files: nothing from outside is parsed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
PUBLISHED = "ghcr.io/boreale-labs/lantern-bridge"
NAME = "lantern-bridge-packaging"


def run(*command: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    print("+", " ".join(command), flush=True)
    done = subprocess.run(command, cwd=cwd, env=os.environ | (env or {}), capture_output=True, text=True, check=False)
    if done.returncode:
        sys.exit(f"{done.stdout}\n{done.stderr}\nfailed ({done.returncode}): {' '.join(command)}")
    return done.stdout


def as_root(*command: str) -> str:
    return run(*command) if os.geteuid() == 0 else run("sudo", "-n", *command)


def folder(where: Path, uid: int, gid: int, mode: int = 0o755) -> Path:
    where.mkdir(parents=True, exist_ok=True)
    as_root("chown", "-R", f"{uid}:{gid}", str(where))
    as_root("chmod", f"{mode:o}", str(where))
    return where


def release_version() -> str:
    """The version the entries name, which release-please moves with `_version.py`."""
    for line in (PACKAGING / "home-assistant/lantern_bridge/config.yaml").read_text().splitlines():
        if line.startswith("version:"):
            return line.split('"')[1]
    sys.exit("no version in packaging/home-assistant/lantern_bridge/config.yaml")


def copy_with_image(source: Path, to: Path, image: str) -> None:
    """A copy of an entry that runs `image` instead of the release it names."""
    shutil.copytree(source, to, dirs_exist_ok=True)
    named = f"{PUBLISHED}:{release_version()}"
    for file in to.rglob("*.y*ml"):
        file.write_text(file.read_text().replace(named, image))


def serves(container: str, port: int, uid: int, config: str) -> None:
    """The app answers, shows its setup code, keeps its settings as `uid`, and cannot write the games."""
    url = f"http://127.0.0.1:{port}"
    # Asked from inside: from another machine, plain HTTP is answered only when the owner says so
    probe = ("docker", "exec", container, "wget", "-q", "-O", "-", "http://127.0.0.1:8080/.well-known/lantern")
    for attempt in range(60):
        answer = subprocess.run(probe, capture_output=True, text=True, check=False)
        try:
            json.loads(answer.stdout)["uid"]
            break
        except (KeyError, ValueError):
            if attempt == 59:
                sys.exit(f"{run('docker', 'logs', container)}\nnothing answers on {url}")
            time.sleep(1)
    with urllib.request.urlopen(f"{url}/admin/", timeout=10) as answer:  # noqa: S310
        assert answer.status == 200, answer.status
    logs = subprocess.run(["docker", "logs", container], capture_output=True, text=True, check=True)
    assert "setup code" in logs.stdout + logs.stderr, "the setup code is not in the log"
    # The bridge's own process: `docker exec` would answer as the image's user
    status = run(
        "docker",
        "exec",
        container,
        "sh",
        "-c",
        # Not this shell, whose own words name it too: by the order of the names it can come first
        "for p in /proc/[0-9]*; do [ $p != /proc/$$ ] && tr '\\0' ' ' <$p/cmdline | grep -q 'lantern-bridge serve'"
        " && grep ^Uid: $p/status && break; done",
    )
    assert status.split()[1] == str(uid), f"runs as {status.split()[1]}, not {uid}"
    assert run("docker", "exec", container, "stat", "-c", "%u", config).strip() == str(uid), "the settings' owner"
    run("docker", "exec", container, "sh", "-c", "test -d /games || exit 0; ! touch /games/written 2>/dev/null")
    print(f"{container}: serves, as {uid}, games read-only")


def remove(*containers: str) -> None:
    subprocess.run(["docker", "rm", "--force", *containers], capture_output=True, check=False)


def unraid(work: Path, image: str, catalog: Path | None) -> None:
    """Unraid has no check to run: the XML is read as dockerMan reads it, into a `docker run`."""
    profile = ET.parse(PACKAGING / "unraid/ca_profile.xml").getroot()
    assert (profile.findtext("Profile") or "").strip(), "ca_profile.xml needs a <Profile>"
    app = ET.parse(PACKAGING / "unraid/templates/lantern-bridge.xml").getroot()
    for tag in ("Name", "Repository", "Overview", "Category", "Support", "Project", "Icon", "WebUI"):
        assert (app.findtext(tag) or "").strip(), f"<{tag}> is empty"
    assert app.findtext("Repository") == f"{PUBLISHED}:latest"
    command = ["docker", "run", "--detach", "--name", NAME, *(app.findtext("ExtraParams") or "").split()]
    for item in app.findall("Config"):
        kind, target = item.get("Type"), item.get("Target", "")
        if kind == "Port":
            command += ["--publish", f"127.0.0.1:18080:{target}"]
        elif kind == "Path":
            # dockerMan creates a missing host folder as nobody:users
            host = folder(work / target.strip("/"), 99, 100)
            command += ["--volume", f"{host}:{target}:{item.get('Mode')}"]
    run(*command, image)
    serves(NAME, 18080, 99, "/config/config.toml")


def compose(project: Path, *files: Path, env: dict[str, str] | None = None) -> list[str]:
    command = ["docker", "compose", "--project-directory", str(project), "--project-name", NAME]
    for file in files:
        command += ["--file", str(file)]
    return command


def casaos(work: Path, image: str, catalog: Path | None) -> None:
    entry = PACKAGING / "casaos/Apps/LanternBridge"
    if catalog:
        copy_with_image(entry, catalog / "Apps/LanternBridge", f"{PUBLISHED}:{release_version()}")
        script = catalog / ".github/actions/validate-compose/scripts/validate_compose.py"
        report = work / "report.json"
        print(
            run(sys.executable, str(script), "--report-json", str(report), "--app-path", "LanternBridge", cwd=catalog)
        )
        assert not json.loads(report.read_text()).get("issues"), report.read_text()
    copy_with_image(entry, work / "app", image)
    file = work / "app/docker-compose.yml"
    data = work / "DATA"
    file.write_text(file.read_text().replace("/DATA/", f"{data}/").replace('published: "8080"', 'published: "18080"'))
    # As CasaOS leaves them: the app's folder is root's
    folder(data / "AppData/lantern-bridge/config", 0, 0)
    folder(data / "Media/Games", 0, 0)
    run(*compose(work / "app", file), "up", "--detach", env={"AppID": "lantern-bridge"})
    serves(f"{NAME}-lantern-bridge-1", 18080, 10001, "/config/config.toml")


def umbrel(work: Path, image: str, catalog: Path | None) -> None:
    entry = PACKAGING / "umbrel/lantern-bridge"
    if catalog:
        copy_with_image(entry, catalog / "lantern-bridge", f"{PUBLISHED}:{release_version()}")
        run("npm", "ci", "--ignore-scripts", "--silent", cwd=catalog)
        # The release's image does not exist before the release, and it is pinned by digest only
        # when the entry is submitted: those two checks wait for that day
        done = subprocess.run(
            ["node", ".tools/lint-apps.mjs", "lantern-bridge", "--format", "github"],
            cwd=catalog,
            capture_output=True,
            text=True,
            check=False,
        )
        # What waits for that day, and the security options the catalog asks to justify in its own pull request,
        # are said as plain lines: as the linter prints them, they are an error and a warning on a green run
        waiting = ("must include both a tag and", "justify this in the PR")
        lines = done.stdout.splitlines()
        for line in lines:
            known = line.startswith("::") and any(words in line for words in waiting)
            print(f"for the day of submission: {line.rsplit('::', 1)[-1]}" if known else line)
        print(done.stderr)
        errors = [line for line in lines if line.startswith("::error") and "digest" not in line]
        assert not errors, "\n".join(errors)
        assert done.returncode == 0 or "::error" in done.stdout, "the linter did not run"
    app = work / "app-data"
    copy_with_image(entry, app, image)
    folder(app / "data", 1000, 1000)
    as_root("env", f"PATH={os.environ['PATH']}", str(app / "hooks/pre-start"))
    downloads = folder(work / "umbrel/data/storage/downloads", 1000, 1000)
    assert downloads.is_dir()
    # app_proxy is umbrelOS's own: not a container here
    override = work / "override.yml"
    override.write_text(
        "services:\n  app_proxy:\n    image: none\n    profiles: [umbrel]\n"
        "  server:\n    ports: ['127.0.0.1:18080:8080']\n"
    )
    env = {"APP_DATA_DIR": str(app), "UMBREL_ROOT": str(work / "umbrel")}
    run(*compose(app, app / "docker-compose.yml", override), "up", "--detach", env=env)
    serves(f"{NAME}-server-1", 18080, 1000, "/config/config.toml")
    settings = run("docker", "exec", f"{NAME}-server-1", "cat", "/config/config.toml")
    # The hook's proxies are still there once the bridge has completed the file
    assert tomllib.loads(settings)["trusted_proxies"] == ["10.21.0.0/16"], settings


def home_assistant(work: Path, image: str, catalog: Path | None) -> None:
    """The add-on linter runs in the workflow (it is a GitHub action); here, the app is built and run."""
    repository, _, tag = image.rpartition(":")
    built = f"{NAME}:ha"
    run(
        "docker", "build", "--quiet", "--build-arg", f"IMAGE={repository}", "--build-arg", f"BUILD_VERSION={tag}",
        "--tag", built, str(PACKAGING / "home-assistant/lantern_bridge"),
    )  # fmt: skip
    # As the Supervisor gives them: /data root's, with its options
    data = folder(work / "data", 0, 0)
    as_root("sh", "-c", f"echo '{{}}' > {data}/options.json")
    media = folder(work / "games", 0, 0)
    run(
        "docker", "run", "--detach", "--init", "--name", NAME, "--publish", "127.0.0.1:18080:8080",
        "--volume", f"{data}:/data", "--volume", f"{media}:/games:ro", built,
    )  # fmt: skip
    serves(NAME, 18080, 10001, "/data/config.toml")


def truenas(work: Path, image: str, catalog: Path | None) -> None:
    """TrueNAS's entry is a template of its library: only its own script can render and run it."""
    if not catalog:
        sys.exit("truenas needs --catalog, a checkout of github.com/truenas/apps")
    entry = catalog / "ix-dev/community/lantern-bridge"
    shutil.copytree(PACKAGING / "truenas/ix-dev/community/lantern-bridge", entry, dirs_exist_ok=True)
    repository, _, tag = image.rpartition(":")
    values = entry / "ix_values.yaml"
    text = values.read_text().replace(f"repository: {PUBLISHED}", f"repository: {repository}")
    values.write_text(text.replace(f'tag: "{release_version()}"', f'tag: "{tag}"'))
    print(
        run(
            sys.executable, ".github/scripts/ci.py", "--train", "community", "--app", "lantern-bridge",
            "--test-file", "basic-values.yaml", cwd=catalog,
        )
    )  # fmt: skip


TARGETS = {"unraid": unraid, "truenas": truenas, "casaos": casaos, "umbrel": umbrel, "home-assistant": home_assistant}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", choices=TARGETS)
    parser.add_argument("--image", default="lantern-bridge:ci")
    parser.add_argument("--catalog", type=Path)
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="packaging-"))
    try:
        TARGETS[args.target](work, args.image, args.catalog.resolve() if args.catalog else None)
    finally:
        remove(NAME, f"{NAME}-lantern-bridge-1", f"{NAME}-permissions-1", f"{NAME}-server-1")
        subprocess.run(["docker", "network", "rm", f"{NAME}_default"], capture_output=True, check=False)
        if os.geteuid() == 0:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
