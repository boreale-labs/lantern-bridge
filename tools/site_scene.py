"""The place the Bridge's site opens on (tools/build_site.py): a lit arch over the lake, from a library on one shore to
the houses on the other. Drawn in the classes of boreale-site's landscape.css, whose colours follow the visitor's theme;
the sky, the mountains, the water and the reflection are the library's (boreale_site/landscape.py's scene()).
"""

from boreale_site.landscape import HORIZON, glow, pine, shore

DECK = HORIZON - 12  # the top of the roadway


def bridge(left: int, right: int, rise: int, bays: int, thick: float) -> str:
    """The arch of the logo, from `left` to `right`, `rise` over the roadway; a lamp at the foot of each hanger."""
    middle, half = (left + right) / 2, (right - left) / 2
    step = (right - left) / bays
    posts = [left + step * k for k in range(1, bays)]
    out = []
    for x in posts:
        top = DECK - rise * (1 - ((x - middle) / half) ** 2)
        out.append(f"M{x:.1f} {top:.1f}V{DECK}")
    hangers = f'<path class="s-line span" stroke-width="{thick * 0.22:.1f}" opacity=".75" d="{"".join(out)}"/>'
    arch = f'<path class="s-line span" stroke-width="{thick}" d="M{left} {DECK + 4}Q{middle:.0f} {DECK + 4 - 2 * rise} {right} {DECK + 4}"/>'
    over = thick * 4
    road = f'<rect class="s-steel road" x="{left - over:.0f}" y="{DECK}" width="{right - left + 2 * over:.0f}" height="{thick * 0.95:.1f}" rx="{thick * 0.45:.1f}"/>'
    piers = "".join(f'<path class="s-build" d="M{x - 13} {DECK + 6}h26l5 26h-36z"/>' for x in (left, right))
    # Lit one after the other as a load of games goes over, from the library to the houses (site.css).
    lights = "".join(f'<g class="lamp lamp-{k}">{glow(round(x, 1), DECK - 9, 34)}</g>' for k, x in enumerate(posts, 1))
    lamps = "".join(
        f'<rect class="s-window" x="{x - 4:.1f}" y="{DECK - 16}" width="8" height="13" rx="2.500"/>' for x in posts
    )
    # The load that goes over, a light on the roadway.
    load = f'<g class="load">{glow(left, DECK - 5, 30)}<rect class="s-window" x="{left - 9}" y="{DECK - 9}" width="18" height="9" rx="3"/></g>'
    return piers + lights + hangers + arch + load + road + lamps


def library(x: int, width: int, height: int, floors: int) -> str:
    """A tall house of shelves: on each floor, lit spines of uneven heights."""
    top = HORIZON - height
    out = [
        f'<path class="s-build-2" d="M{x - 7} {top}L{x + width / 2:.0f} {top - width * 0.3:.0f} {x + width + 7} {top}v7h-{width + 14}z"/>',
        f'<rect class="s-build" x="{x}" y="{top + 6}" width="{width}" height="{height - 6}"/>',
        glow(x + width / 2, HORIZON - height * 0.45, width * 0.72),
    ]
    floor = (height - 26) / floors
    spines = []
    for row in range(floors):
        foot = top + 18 + floor * (row + 1) - 5
        at, k = x + 11.0, row * 3
        while at < x + width - 14:
            wide = (5, 4, 6, 4)[k % 4]
            tall = floor * (0.62, 0.48, 0.70, 0.56, 0.66)[k % 5]
            if (k * 7 + row * 5) % 9:  # a book is out, here and there
                spines.append(f"M{at:.1f} {foot - tall:.1f}h{wide}v{tall:.1f}h-{wide}z")
            at += wide + 3
            k += 1
    out.append(f'<path class="s-window" d="{"".join(spines)}"/>')
    return "".join(out)


def house(x: int, width: int, height: int, windows: int = 1) -> str:
    """A house under a plain gable, its windows lit."""
    eaves, ridge = HORIZON - height, HORIZON - height - width * 0.42
    out = [
        f'<path class="s-build-2" d="M{x - 9} {eaves + 5}L{x + width / 2:.0f} {ridge:.0f} {x + width + 9} {eaves + 5}l-5 7L{x + width / 2:.0f} {ridge + 12:.0f} {x - 4} {eaves + 12}z"/>',
        f'<path class="s-build" d="M{x} {eaves + 6}L{x + width / 2:.0f} {ridge + 9:.0f} {x + width} {eaves + 6}V{HORIZON}H{x}z"/>',
        glow(x + width / 2, HORIZON - height * 0.55, width * 0.8),
    ]
    pane = width * 0.24
    start = x + width / 2 - (windows * pane + (windows - 1) * 5) / 2
    for k in range(windows):
        out.append(
            f'<rect class="s-window" x="{start + k * (pane + 5):.1f}" y="{HORIZON - height * 0.78:.1f}" width="{pane:.1f}" height="{height * 0.42:.1f}"/>'
        )
    return "".join(out)


def pines(*trees: tuple[int, int]) -> str:
    return "".join(pine(x, height) for x, height in trees)


WIDE = (
    pines((96, 74), (132, 118), (170, 88), (1328, 92), (1364, 134), (1398, 80))
    + library(214, 112, 158, 5)
    + house(1092, 66, 46)
    + house(1176, 84, 62, 2)
    + house(1276, 58, 40)
    + bridge(414, 1026, 168, 13, 11)
)
PHONE = library(438, 58, 92, 4) + house(944, 54, 42, 2) + bridge(540, 900, 112, 9, 8.5)
GROUND = (
    f'<g class="s-wide">{shore(-120, 520)}{shore(920, 1560)}</g>'
    f'<g class="s-phone">{shore(120, 640)}{shore(800, 1320)}</g>'
)
