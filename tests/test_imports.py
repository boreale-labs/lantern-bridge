# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A module can be the first one imported: `tools/openapi.py` starts with `app`."""

from __future__ import annotations

import subprocess
import sys

import pytest


@pytest.mark.parametrize("module", ["app", "people"])
def test_it_imports_on_its_own(module: str) -> None:
    subprocess.run([sys.executable, "-c", f"import lantern_bridge.{module}"], check=True)
