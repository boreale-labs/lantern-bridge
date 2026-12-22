#!/usr/bin/env python3
"""Delete the old dev images from ghcr.io, and nothing a release needs (prune-images.yml).

A version of the package is a manifest: the index of an image, one platform of it, or an attestation about it. Only
the names `sha-<commit>` expire; every other name (`dev`, `stable`, `latest`, `1.2.3`...) is kept whatever its age.
So: mark what stays (every image under a name that does not expire, the recent `sha-` ones, their platforms and
their attestations), then delete the rest once it is old. The marking reads the manifests: one that cannot be read
stops everything before the first deletion.

    GH_TOKEN=... python3 tools/prune_images.py [--delete]      (without --delete: only says what it would do)
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

OWNER, PACKAGE = "boreale-labs", "lantern-bridge"
API = f"https://api.github.com/orgs/{OWNER}/packages/container/{PACKAGE}/versions"
KEEP_DAYS = 30
KEEP_LAST = 10
_DEV = re.compile(r"sha-[0-9a-f]{7,40}")
#: Where the attestations of an image are listed, for a registry without the referrers API
_ATTESTATIONS = re.compile(r"sha256-([0-9a-f]{64})")
_ACCEPT = ", ".join(
    f"application/vnd.{kind}+json"
    for kind in (
        "oci.image.index.v1",
        "oci.image.manifest.v1",
        "docker.distribution.manifest.list.v2",
        "docker.distribution.manifest.v2",
    )
)

Manifest = dict[str, Any]


@dataclass(frozen=True)
class Version:
    id: int
    digest: str
    tags: tuple[str, ...]
    #: Its last push or change of name
    changed: datetime


def expired(
    versions: Iterable[Version], manifest: Callable[[str], Manifest], now: datetime, days: int, last: int
) -> list[Version]:
    """The versions to delete."""
    versions = list(versions)
    before = now - timedelta(days=days)
    dev = [v for v in versions if v.tags and all(_DEV.fullmatch(t) for t in v.tags)]
    recent = {v.digest for v in sorted(dev, key=lambda v: v.changed, reverse=True)[:last]}

    def stays(v: Version) -> bool:
        if v.changed >= before or v.digest in recent:
            return True
        return any(not _DEV.fullmatch(t) and not _ATTESTATIONS.fullmatch(t) for t in v.tags)

    kept: set[str] = set()

    def keep(digest: str) -> None:
        if digest not in kept:
            kept.add(digest)
            for child in manifest(digest).get("manifests", []):
                keep(child["digest"])

    for v in versions:
        if stays(v):
            keep(v.digest)
    # What speaks of something kept is kept, until nothing more is found
    while True:
        found = [v for v in versions if v.digest not in kept and _subjects(v, manifest) & kept]
        if not found:
            return [v for v in versions if v.digest not in kept]
        for v in found:
            keep(v.digest)


def _subjects(version: Version, manifest: Callable[[str], Manifest]) -> set[str]:
    named = {f"sha256:{m[1]}" for t in version.tags if (m := _ATTESTATIONS.fullmatch(t))}
    subject = manifest(version.digest).get("subject")
    return named | {subject["digest"]} if subject else named


def _open(url: str, headers: dict[str, str], method: str = "GET") -> bytes:
    request = urllib.request.Request(url, headers=headers, method=method)  # noqa: S310  (https, written above)
    with urllib.request.urlopen(request, timeout=30) as reply:  # noqa: S310
        body: bytes = reply.read()
        return body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Delete the old dev images from ghcr.io.")
    parser.add_argument("--delete", action="store_true", help="delete them (default: only list them)")
    parser.add_argument("--days", type=int, default=KEEP_DAYS, help="keep what is younger (default: %(default)s)")
    parser.add_argument("--last", type=int, default=KEEP_LAST, help="keep the last dev images (default: %(default)s)")
    args = parser.parse_args(argv)
    token = os.environ["GH_TOKEN"]
    api = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    versions: list[Version] = []
    page = 1
    while rows := json.loads(_open(f"{API}?per_page=100&page={page}", api)):
        for row in rows:
            tags = tuple(row["metadata"]["container"]["tags"])
            versions.append(Version(row["id"], row["name"], tags, datetime.fromisoformat(row["updated_at"])))
        page += 1

    basic = base64.b64encode(f"token:{token}".encode()).decode()
    scope = f"https://ghcr.io/token?service=ghcr.io&scope=repository:{OWNER}/{PACKAGE}:pull"
    pull = json.loads(_open(scope, {"Authorization": f"Basic {basic}"}))["token"]
    read: dict[str, Manifest] = {}

    def manifest(digest: str) -> Manifest:
        if digest not in read:
            url = f"https://ghcr.io/v2/{OWNER}/{PACKAGE}/manifests/{digest}"
            read[digest] = json.loads(_open(url, {"Authorization": f"Bearer {pull}", "Accept": _ACCEPT}))
        return read[digest]

    old = expired(versions, manifest, datetime.now(UTC), args.days, args.last)
    for v in old:
        print(f"{'delete' if args.delete else 'would delete'} {v.digest} {' '.join(v.tags)} ({v.changed:%Y-%m-%d})")
        if args.delete:
            _open(f"{API}/{v.id}", api, "DELETE")
    print(f"{len(old)} of {len(versions)} versions {'deleted' if args.delete else 'to delete'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
