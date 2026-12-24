"""The landscape of the pages that ask for no other file (admin/templates/_alone_scene.html), as shapes: the mountains of
boreale-site's pictures, by the same lines, drawn flat.

    python tools/alone_scene.py   (needs numpy and Pillow, as boreale-site's draw_landscape.py does)

Run it again when library/boreale-site draws its mountains anew.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "library/boreale-site/tools"))
sys.dont_write_bytecode = True

import draw_landscape as drawn  # noqa: E402

OUT = ROOT / "src/lantern_bridge/admin/templates/_alone_scene.html"
GROUND = drawn.SHORE - 8  # where what stands on the shore is drawn from
# seed, height, period, opening: those of draw(); then how far a point may be from the line it leaves out
RIDGES = ((100, 268, 430, 0.34, 2.6), (209, 214, 360, 0.56, 2.4), (319, 150, 300, 0.72, 2.0), (433, 88, 240, 0.82, 1.6))

HEAD = """{# The landscape of a page that asks for no other file: the mountains, flat, in the classes of alone.html, whose colours
   follow the theme. Made by tools/alone_scene.py, never by hand. #}
"""


def simplified(points: list[tuple[int, float]], off: float) -> list[tuple[int, float]]:
    """The points a line needs to stay within `off` of itself."""
    (x0, y0), (x1, y1) = points[0], points[-1]
    away = [abs(y - y0 - (y1 - y0) * (x - x0) / (x1 - x0)) for x, y in points]
    most = max(range(len(points)), key=away.__getitem__)
    if away[most] <= off or len(points) < 3:
        return [points[0], points[-1]]
    return [*simplified(points[: most + 1], off)[:-1], *simplified(points[most:], off)]


def ridge(seed: int, height: int, period: int, opening: float, off: float) -> str:
    line = drawn.ridge(seed, height, period, opening)
    points = simplified([(int(x), float(y)) for x, y in zip(drawn.X[::4], line[::4], strict=True)], off)
    x, y = points[0][0], round(points[0][1])
    out = [f"M{x} {drawn.SHORE}V{y}"]
    for at, up in points[1:]:
        out.append(f"l{at - x} {round(up) - y}")
        x, y = at, round(up)
    return "".join([*out, f"V{drawn.SHORE}z"])


def main() -> None:
    shapes = "\n".join(f'<path class="r{k}" d="{ridge(*one)}"/>' for k, one in enumerate(RIDGES))
    OUT.write_text(f"{HEAD}{shapes}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
