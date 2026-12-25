# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A homebrew source for the demo: made-up homebrew in Bivouac's open format, that nothing asks of the internet."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from homebrew_host import Host, packed
from lantern_bridge.config import BIVOUAC

EXAMPLE = "https://projects.example.org/"
OVERCLOCK = {
    "kind": "brick",
    "what": "Raising the memory clock can corrupt the storage of the console",
    "protect": "Back up the storage of the console and the SD card first",
    "source": EXAMPLE + "amber-clock",
    "quote": "memory overclocking can corrupt the storage",
}
#: id, name, what it does, category, level, author, and the rest of its sheet
APPS = (
    ("pocket-shelf", "Pocket Shelf", "Browses the games of your own server and installs them", "files", "summit",
     "harbor-lights", {"features": ["Resumes a download that was cut", "Checks every file it installs"],
                       "goes_with": ["night-tiles"], "version": "2.7.0"}),
    ("tidewatch", "Tidewatch", "Shows temperatures and frame rates over a game", "overlays", "ridge", "harbor-lights",
     {"links": {"needs": [{"id": "lantern-menu"}]}, "version": "1.4.2",
      "risks": [{"kind": "crash", "what": "Some games stop when it opens", "protect": "Close it before those games",
                 "source": EXAMPLE + "tidewatch"}]}),
    ("lantern-menu", "Lantern Menu", "The menu that opens the overlays over a game", "overlays", "ridge", "moss-lab",
     {"goes_with": ["tidewatch"]}),
    ("amber-clock", "Amber Clock", "Sets the clocks of the processor for each game", "system", "ridge", "cinder-works",
     {"risks": [OVERCLOCK], "features": ["Sets its clocks by game", "Opens as an overlay"],
      "links": {"needs": [{"id": "lantern-menu"}]}}),
    ("quiet-clock", "Quiet Clock", "Lowers the clocks to save the battery", "system", "trail", "moss-lab", {}),
    ("save-lagoon", "Save Lagoon", "Backs up saved games and puts them back", "saves", "summit", "moss-lab",
     {"features": ["Keeps several copies of each game", "Sends them to a computer"]}),
    ("old-lagoon", "Old Lagoon", "Backs up saved games", "saves", "valley", "paper-boats",
     {"upkeep": {"state": "unmaintained"}, "links": {"replacements": [{"id": "save-lagoon"}]}}),
    ("night-tiles", "Night Tiles", "Dark themes for the home screen", "themes", "trail", "paper-boats", {}),
    ("reed-player", "Reed Player", "Plays the music of the SD card", "media", "ridge", "cinder-works",
     {"console": "switch2"}),
    ("kite-stream", "Kite Stream", "Plays the games of a computer of the house", "streaming", "ridge", "harbor-lights",
     {}),
    ("fern-files", "Fern Files", "A file manager with two panes", "files", "ridge", "moss-lab", {}),
    ("open-gate", "Open Gate", "Gives the SD card to the computers of the network", "network", "trail", "paper-boats",
     {"risks": [{"kind": "security", "what": "Whoever is on the same network can read the SD card",
                 "protect": "Turn it off when you have finished", "source": EXAMPLE + "open-gate"}]}),
    ("root-kit-bag", "Kit Bag", "Tools for several folders of the SD card", "system", "trail", "cinder-works",
     {"data": packed({"config/kit-bag/settings.ini": b"[kit]"}), "file_name": "kit-bag.zip",
      "install": {"how": "archive"}}),
)  # fmt: skip


def host() -> Host:
    made = Host(BIVOUAC, "dev.boreale.bivouac", "Bivouac")
    for ident, name, summary, category, level, author, more in APPS:
        fields = {
            "name": name,
            "summary": summary,
            "category": category,
            "level": level,
            "owner": {"login": author},
            "license": "MIT",
            "repository": f"{EXAMPLE}{ident}",
            **more,
        }
        made.app(ident, fields.pop("data", None), console=fields.pop("console", "switch"), **fields)
    made.publish()
    return made


def fill(app: object, *chosen: str) -> None:
    """Gives the source to a bridge that is not running, reads it once, and offers these."""
    service = app.state.runtime.homebrew_sources  # type: ignore[attr-defined]
    service.fetcher.close()
    service.fetcher = host().fetcher()
    service.pass_()
    key = next(iter(service.shelves))
    for ident in chosen:
        service.choose(key, ident)
    service.pass_()
    threading.Thread(target=service.run, args=(threading.Event(),), daemon=True).start()
