# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The website's page about a second bridge names buttons of the administration: each language's page has to call
them as those pages do."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lantern_bridge.admin.i18n import translator

CATALOGS = sorted((Path(__file__).resolve().parent.parent / "site" / "i18n").glob("*.json"))


@pytest.mark.parametrize("catalog", CATALOGS, ids=lambda path: path.stem)
def test_the_buttons_have_the_names_the_page_gives_them(catalog: Path) -> None:
    said = json.loads(catalog.read_text(encoding="utf-8"))
    tr = translator("en" if catalog.stem == "en-US" else catalog.stem)
    for key, label in (
        ("several_mir_x", "Serve its files as a mirror"),
        ("several_on_x", "Let the consoles go on there"),
        ("several_std_x", "Start it here…"),
    ):
        assert f"<em>{tr(label).rstrip('…')}</em>" in said[key], key
