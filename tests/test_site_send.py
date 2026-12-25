# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The website's page about sending a game names the buttons of a person's own pages: each language's page has to call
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
    for key, label in (("send_pick_x", "Send to a console"), ("send_after_x", "Sent to my consoles")):
        assert f"<em>{tr(label)}</em>" in said[key], key
