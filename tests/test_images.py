"""The published container images: what they say of themselves, the names a release takes, and which old ones go."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from lantern_bridge import __version__, build

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2027, 3, 1, tzinfo=UTC)
COMMIT = "499fc75" + "0" * 33


@pytest.mark.parametrize(
    ("channel", "revision", "expected"),
    [
        ("", "", __version__),
        ("dev", COMMIT, f"{__version__} (dev, 499fc75)"),
        ("dev", "<b>", f"{__version__} (dev)"),
        ("stable", COMMIT, f"{__version__} (stable)"),
        ("nightly", COMMIT, __version__),
    ],
)
def test_the_version_names_the_channel_of_a_published_image(
    monkeypatch: pytest.MonkeyPatch, channel: str, revision: str, expected: str
) -> None:
    monkeypatch.setenv("LANTERN_BRIDGE_CHANNEL", channel)
    monkeypatch.setenv("LANTERN_BRIDGE_REVISION", revision)
    assert build.label() == expected


@pytest.mark.skipif(sys.platform != "linux" or shutil.which("bash") is None, reason="a script of the CI, on Linux")
@pytest.mark.parametrize(
    ("version", "released", "expected"),
    [
        ("0.1.0", "", "0.1 stable latest"),
        ("0.10.0", "0.9.0 0.10.0 0.2.1", "0.10 stable latest"),
        ("0.1.1", "0.1.0 0.2.0", "0.1"),
        ("0.1.0", "0.1.0 0.1.1", ""),
        ("1.0.0", "0.9.0", "1.0 1 stable latest"),
        ("1.2.1", "1.2.0 1.10.0 2.0.0", "1.2"),
        ("1.10.1", "1.10.0 1.2.0 2.0.0 10.0.0", "1.10 1"),
    ],
)
def test_a_release_moves_only_the_names_it_is_the_newest_of(version: str, released: str, expected: str) -> None:
    done = subprocess.run(
        [str(ROOT / ".github" / "scripts" / "moving_tags.sh"), version],
        input="\n".join(released.split()),
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == expected


def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("prune_images", ROOT / "tools" / "prune_images.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class Registry:
    def __init__(self) -> None:
        self.tool = _tool()
        self.versions: list[Any] = []
        self.manifests: dict[str, dict[str, Any]] = {}

    def add(self, name: str, age: int, *tags: str, **manifest: Any) -> str:
        digest = "sha256:" + name.encode().hex().ljust(64, "0")
        self.versions.append(self.tool.Version(len(self.versions), digest, tags, NOW - timedelta(days=age)))
        self.manifests[digest] = manifest
        return digest

    def image(self, name: str, age: int, *tags: str) -> set[str]:
        """An index, its platforms, and an attestation found both ways: by a tag, and by its subject."""
        parts = [self.add(f"{name}-{arch}", age) for arch in ("amd64", "arm64")]
        index = self.add(name, age, *tags, manifests=[{"digest": d} for d in parts])
        bundle = self.add(f"{name}-att", age)
        listing = self.add(f"{name}-list", age, index.replace(":", "-"), manifests=[{"digest": bundle}])
        referrer = self.add(f"{name}-ref", age, subject={"digest": index})
        return {*parts, index, bundle, listing, referrer}

    def expired(self, last: int = 1) -> set[str]:
        return {v.digest for v in self.tool.expired(self.versions, self.manifests.__getitem__, NOW, 30, last)}


def test_only_the_old_dev_images_go_with_their_platforms_and_attestations() -> None:
    registry = Registry()
    registry.image("release", 400, "0.1.0", "0.1", "stable", "latest")
    registry.image("former release", 500, "0.0.9")
    registry.image("dev", 90, "sha-aaaaaaa", "dev")
    registry.image("recent", 3, "sha-bbbbbbb")
    old = registry.image("old", 60, "sha-ccccccc")
    replaced = registry.image("replaced", 60)
    assert registry.expired() == old | replaced


def test_the_last_dev_images_stay_whatever_their_age() -> None:
    registry = Registry()
    registry.image("last", 60, "sha-aaaaaaa")
    older = registry.image("older", 61, "sha-bbbbbbb")
    assert registry.expired(last=1) == older


def test_a_manifest_that_cannot_be_read_stops_everything() -> None:
    registry = Registry()
    registry.image("old", 60, "sha-aaaaaaa")
    registry.manifests.pop(registry.add("release", 400, "0.1.0"))
    with pytest.raises(KeyError):
        registry.expired(last=0)
