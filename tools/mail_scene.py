# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The landscape at the top of the e-mails (src/lantern_bridge/mail/pictures/), at night and by day: the one of the pages
that ask for no other file (admin/templates/alone.html), as a picture, for a mailbox shows no drawing.

    uv run --with pillow python tools/mail_scene.py [<chromium>]

Run it again when that landscape changes.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from jinja2 import Environment, PackageLoader
from PIL import Image

from lantern_bridge.admin import opening, words

OUT = Path(__file__).resolve().parent.parent / "src/lantern_bridge/mail/pictures"
WIDTH, HEIGHT = 600, 190  # as a message shows it; drawn twice as large
#: The page without its words, its land cut where the lake melts into the page.
ONLY = "<style>header,main{display:none!important}body{--h:150px!important}</style>"


def main() -> None:
    chromium = sys.argv[1] if len(sys.argv) > 1 else shutil.which("chromium") or "chromium"
    env = Environment(loader=PackageLoader("lantern_bridge.admin", "templates"), autoescape=True)
    words.install(env)
    env.globals["still"] = {"top": opening.STILL, "looks": opening.looks()}
    OUT.mkdir(exist_ok=True)
    for light, theme in (("night", "dark"), ("day", "light")):
        page = (
            env.get_template("alone.html").render(theme=theme, lang="en", name="").replace("</head>", ONLY + "</head>")
        )
        with tempfile.TemporaryDirectory() as folder:
            source, shot = Path(folder) / "page.html", Path(folder) / "shot.png"
            source.write_text(page, encoding="utf-8")
            subprocess.run(  # noqa: S603
                [chromium, "--headless", "--no-sandbox", "--hide-scrollbars", "--force-device-scale-factor=2",
                 f"--window-size={WIDTH},600", f"--screenshot={shot}", source.as_uri()],
                check=True, capture_output=True,
            )  # fmt: skip
            picture = Image.open(shot).convert("RGB").crop((0, 0, WIDTH * 2, HEIGHT * 2))
        few = picture.quantize(192, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)
        few.save(OUT / f"{light}.png", optimize=True)


if __name__ == "__main__":
    main()
