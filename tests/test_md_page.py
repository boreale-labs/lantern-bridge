# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The website's operating guide (tools/md_page.py): where the links of docs/operations*.md lead once on the site."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "md_page.py"


@pytest.mark.parametrize(
    ("target", "address"),
    [
        ("operations.md", "https://bridge.lantern.boreale.dev/operations/"),
        ("other.md", "https://github.com/boreale-labs/lantern-bridge/blob/main/docs/other.md"),
        ("../SECURITY.md", "https://github.com/boreale-labs/lantern-bridge/blob/main/SECURITY.md"),
        ("#backup", "#backup"),
        ("https://example.org/", "https://example.org/"),
    ],
)
def test_a_link_of_the_guide_leads_to_a_page_that_exists(target: str, address: str) -> None:
    spec = importlib.util.spec_from_file_location("md_page", SCRIPT)
    assert spec is not None and spec.loader is not None
    md_page = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(md_page)
    assert f'href="{address}"' in md_page.inline(f"[a link]({target})")
