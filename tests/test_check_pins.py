"""The check that a release's submodules are on releases (.github/scripts/check_pins.sh), over local repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / ".github" / "scripts" / "check_pins.sh"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("bash") is None, reason="a script of the CI, on Linux"
)


def _git(folder: Path, *arguments: str) -> str:
    # No configuration of the machine's (signing, hooks)
    environment = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.org"]
    done = subprocess.run(
        ["git", *identity, *arguments], cwd=folder, env=environment, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _library(folder: Path) -> str:
    folder.mkdir()
    _git(folder, "init", "--quiet")
    _git(folder, "commit", "--quiet", "--allow-empty", "-m", "one")
    return _git(folder, "rev-parse", "HEAD")


def _check(folder: Path, pins: dict[str, tuple[Path, str]]) -> subprocess.CompletedProcess[str]:
    """A repository with these submodules (path: repository, commit), checked."""
    folder.mkdir()
    _git(folder, "init", "--quiet")
    lines = [f'[submodule "{path}"]\n\tpath = {path}\n\turl = {url}\n' for path, (url, _) in pins.items()]
    (folder / ".gitmodules").write_text("".join(lines), encoding="utf-8")
    _git(folder, "add", ".gitmodules")
    for path, (_, commit) in pins.items():
        _git(folder, "update-index", "--add", "--cacheinfo", f"160000,{commit},{path}")
    _git(folder, "commit", "--quiet", "-m", "pins")
    environment = {name: value for name, value in os.environ.items() if name != "GITHUB_STEP_SUMMARY"}
    return subprocess.run([str(SCRIPT), str(folder)], env=environment, capture_output=True, text=True, check=False)


def test_every_submodule_on_a_version_tag_passes(tmp_path: Path) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    pins = {"sdk": (one, _library(one)), "library/site": (two, _library(two))}
    _git(one, "tag", "v0.6.0")
    _git(two, "tag", "-a", "v1.4.0", "-m", "annotated")
    done = _check(tmp_path / "bridge", pins)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines() == ["sdk is v0.6.0", "library/site is v1.4.0"]


@pytest.mark.parametrize("tag", [None, "v1.4.0-rc.1", "vnext"])
def test_one_submodule_on_no_version_fails(tmp_path: Path, tag: str | None) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    pins = {"library/site": (two, _library(two)), "sdk": (one, _library(one))}
    _git(one, "tag", "v0.6.0")
    if tag:
        _git(two, "tag", tag)
    done = _check(tmp_path / "bridge", pins)
    assert done.returncode == 1
    assert "::error::library/site is on" in done.stdout
    assert "sdk is v0.6.0" in done.stdout


def test_a_repository_that_does_not_answer_fails(tmp_path: Path) -> None:
    one = tmp_path / "one"
    commit = _library(one)
    done = _check(tmp_path / "bridge", {"sdk": (tmp_path / "gone", commit)})
    assert done.returncode != 0
