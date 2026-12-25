# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The shore a console's page stands on (templates/device.html): a bar for each week it was played, beside its house,
whose windows are lit while the console is here.

Plain SVG on the landscape of the page, whose colours are classes of static/app.css: the pages allow no inline style.
It is drawn twice, for a wide screen and for a phone, and the stylesheet shows one. A week nobody knows of has a
question mark, never a zero, and all of it is in the table of the page too.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from lantern.telemetry import week_start
from markupsafe import Markup

from lantern_bridge.admin import words
from lantern_bridge.telemetry import Sheet

WEEKS = 12  # what an app sends at most
_LEAST = 240  # minutes: a console hardly played does not get bars as high as one that is played every day


@dataclass(frozen=True, slots=True)
class Week:
    monday: date
    minutes: int | None  # None: not known
    counted: bool = False  # one of those the sheet adds up


@dataclass(frozen=True, slots=True)
class _Cut:
    """The drawing for one width of screen, in its own units: the ground is at `height`."""

    name: str
    width: int
    height: int
    weeks: int
    step: int
    bar: int
    tallest: int
    house: tuple[int, int, int]  # x, width, height of the walls
    pines: tuple[tuple[int, int], ...]
    every: int  # a date under one week out of so many


_WIDE = _Cut("wide", 940, 178, 12, 62, 38, 146, (788, 100, 72), ((752, 66), (772, 44), (914, 92), (934, 62)), 1)
_NARROW = _Cut("narrow", 358, 132, 6, 45, 28, 100, (292, 54, 42), ((281, 50),), 2)


def weeks(sheet: Sheet, today: date) -> list[Week]:
    """The last weeks of a console, up to this one, from the first that is known. This one is left out while no app has
    said anything of it yet, and a console long silent has weeks nobody knows of."""
    known = {monday: n for week, n in sheet.by_week.items() if (monday := week_start(week)) is not None}
    if not known:
        return []
    now, last = today - timedelta(days=today.weekday()), max(known)
    end = last if last >= now - timedelta(weeks=1) else now
    counted = {last - timedelta(weeks=n) for n in range(sheet.weeks)}
    out = [
        Week(monday, known.get(monday), monday in counted)
        for monday in (end - timedelta(weeks=n) for n in range(WEEKS - 1, -1, -1))
    ]
    first = next((n for n, week in enumerate(out) if week.minutes is not None), len(out))
    return out[first:]


def _pine(x: int, foot: int, height: int) -> str:
    """A pine of four tiers, its foot on the ground."""
    top, right, left = foot - height, "", ""
    for k in range(1, 5):
        y, out = top + height * 0.92 * k / 4, height * 0.17 * (k / 4) ** 0.8
        right += f"L{x + out:.1f} {y:.1f}L{x + out * 0.45:.1f} {y - 1:.1f}"
        left = f"L{x - out * 0.45:.1f} {y - 1:.1f}L{x - out:.1f} {y:.1f}{left}"
    return f'<path class="s-wall" d="M{x} {top}{right}L{x + 1.5} {foot}H{x - 1.5}{left}Z"/>'


def _house(x: int, width: int, height: int, foot: int, name: str) -> str:
    """A house under a plain gable, with two windows and their light."""
    eaves, ridge, middle = foot - height, foot - height - width * 0.42, x + width / 2
    pane = width * 0.24
    size = f'y="{foot - height * 0.78:.1f}" width="{pane:.1f}" height="{height * 0.42:.1f}"'
    panes = "".join(f'<rect class="s-pane" x="{left:.1f}" {size}/>' for left in (middle - pane - 2, middle + 2))
    return (
        f'<path class="s-roof" d="M{x - 8} {eaves + 5}L{middle} {ridge:.1f} {x + width + 8} {eaves + 5}l-5 7'
        f'L{middle} {ridge + 12:.1f} {x - 3} {eaves + 12}z"/>'
        f'<path class="s-wall" d="M{x} {eaves + 6}L{middle} {ridge + 9:.1f} {x + width} {eaves + 6}V{foot}H{x}z"/>'
        f'<circle class="s-glow" cx="{middle}" cy="{foot - height * 0.55:.1f}" r="{width * 0.8:.1f}" '
        f'fill="url(#glow-{name})"/>'
        f"{panes}"
    )


def _draw(cut: _Cut, held: Sequence[Week], lang: str) -> str:
    foot, shown = cut.height, held[-cut.weeks :]
    top = max(_LEAST, *(week.minutes or 0 for week in shown)) if shown else _LEAST
    bars, said = [], []
    for k, week in enumerate(shown):
        middle = cut.bar / 2 + 4 + k * cut.step
        left = middle - cut.bar / 2
        quiet = "" if week.counted else " s-past"
        if week.minutes is None:
            high, text = 12.0, "?"
            bars.append(
                f'<rect class="s-unknown" x="{left + 5}" y="{foot - 6}" width="{cut.bar - 10}" height="3" rx="1.5"/>'
            )
        else:
            high, text = max(3.0, cut.tallest * week.minutes / top), words.roughly(week.minutes, lang)
            turn = min(7, high)  # the round of its corners
            bars.append(
                f'<path class="s-week{quiet}" d="M{left} {foot}V{foot - high + turn:.1f}q0 -{turn:.1f} 7 '
                f'-{turn:.1f}h{cut.bar - 14}q7 0 7 {turn:.1f}V{foot}z"/>'
            )
        said.append(f'<text x="{middle}" y="{foot - high - 8:.1f}">{text}</text>')
        if (len(shown) - 1 - k) % cut.every == 0:
            day = week.monday.isoformat()
            said.append(f'<text class="tickday" data-day="{day}" x="{middle}" y="{foot + 25}">{day[5:]}</text>')
    trees = "".join(_pine(x, foot, height) for x, height in cut.pines)
    place, name = "".join(bars) + trees + _house(*cut.house, foot, cut.name), cut.name
    return (
        f'<svg class="{name}" viewBox="0 0 {cut.width} {foot}" aria-hidden="true"><defs>'
        f'<radialGradient id="glow-{name}"><stop class="s-lit"/><stop class="s-out" offset="1"/></radialGradient>'
        f'<linearGradient id="deep-{name}" x2="0" y2="1"><stop stop-color="#fff" stop-opacity=".5"/>'
        f'<stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>'
        f'<mask id="water-{name}" maskUnits="userSpaceOnUse" x="-20" y="{foot}" width="{cut.width + 40}" height="60">'
        f'<path fill="url(#deep-{name})" d="M-20 {foot + 4}h{cut.width + 40}v56h-{cut.width + 40}z"/></mask></defs>'
        f'<g class="s-mirror" mask="url(#water-{name})"><use href="#place-{name}" '
        f'transform="matrix(1 0 0 -1 0 {2 * foot + 4})"/></g>'
        f'<g id="place-{name}">{place}</g>{"".join(said)}</svg>'
    )


def draw(held: Sequence[Week], lang: str, *, here: bool) -> Markup:
    """The shore of a console: `held` from `weeks`, `here` when it calls the bridge these minutes."""
    drawn = "".join(_draw(cut, held, lang) for cut in (_WIDE, _NARROW))
    return Markup(f'<div class="shore{"" if here else " away"}">{drawn}</div>')  # noqa: S704 (figures and dates alone)
