"""Where the running bridge comes from: the channel and the commit a published image carries.

The container image sets both (Dockerfile, publish-image.yml); a checkout, a package or a local image has neither.
"""

from __future__ import annotations

import os
import re

from lantern_bridge import __version__

CHANNELS = ("dev", "stable")
_COMMIT = re.compile(r"[0-9a-f]{7,64}")


def channel() -> str | None:
    """`dev` (built from main) or `stable` (a release); None outside a published image."""
    value = os.environ.get("LANTERN_BRIDGE_CHANNEL", "")
    return value if value in CHANNELS else None


def revision() -> str | None:
    """The commit the image was built from."""
    value = os.environ.get("LANTERN_BRIDGE_REVISION", "")
    return value if _COMMIT.fullmatch(value) else None


def label() -> str:
    """The version to show: `0.1.0`, `0.1.0 (stable)`, or `0.1.0 (dev, 499fc75)`, a dev image's version being the last
    release's."""
    name, commit = channel(), revision()
    if name is None:
        return __version__
    return f"{__version__} ({name}, {commit[:7]})" if name == "dev" and commit else f"{__version__} ({name})"
