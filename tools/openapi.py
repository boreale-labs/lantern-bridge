# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Writes docs/openapi.json, the description of the bridge's own API, from its code.

    uv run python tools/openapi.py             write it
    uv run python tools/openapi.py --breaking  write it even when something a caller may use is gone

An address, a method, a parameter or a field that disappears breaks whoever uses it. Once a release holds `v1`, that
is for a `v2`: the file is then left as it is unless told otherwise. A test compares the file with the code.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from lantern.uid import new_uid

from lantern_bridge.app import make_app
from lantern_bridge.config import ApiPlan, Config

FILE = Path(__file__).resolve().parent.parent / "docs" / "openapi.json"


def current() -> dict[str, Any]:
    """The description as the code gives it."""
    with tempfile.TemporaryDirectory() as folder:
        app = make_app(Config(uid=new_uid(), api=ApiPlan(enabled=True)), Path(folder), run=False)
        try:
            document: dict[str, Any] = app.state.api.openapi()
        finally:
            app._close(app.current)
    return document


def written(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def promises(document: dict[str, Any]) -> set[str]:
    """What a caller may rely on: each operation with its parameters, each document with its fields."""
    found = set()
    for path, item in document.get("paths", {}).items():
        for method, operation in item.items():
            found.add(f"{method.upper()} {path}")
            found |= {f"{method.upper()} {path} ?{p['name']}" for p in operation.get("parameters", [])}
    for name, schema in document.get("components", {}).get("schemas", {}).items():
        found |= {f"{name}.{field}" for field in schema.get("properties", {})}
    return found


def main() -> int:
    new = current()
    old = json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}
    gone = sorted(promises(old) - promises(new))
    if gone and "--breaking" not in sys.argv[1:]:
        print("gone, which breaks who uses it (--breaking to write it all the same):", *gone, sep="\n  ")
        return 1
    FILE.write_text(written(new), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
