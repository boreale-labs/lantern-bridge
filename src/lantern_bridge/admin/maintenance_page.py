# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the pages show of the maintenance (`lantern_bridge.maintenance`), and what their form asks of it: the bar at the
top of every page of the administration while there is one, the page that plans it, and what the status pages say.

The hour of a form is given as the messages give theirs (`outgoing.moment`): in the zone of the person when the script
runs, else in the server's.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from lantern.limits import NAME, printable
from lantern.server.about import in_language, language_of

from lantern_bridge.admin import outgoing
from lantern_bridge.admin.i18n import LANGUAGES
from lantern_bridge.composer import ComposeError
from lantern_bridge.maintenance import FURTHEST, GRACE, WARN, Keeper, Text, Window

PATH = "/admin/maintenance"
SOON = 86400.0  # a maintenance planned is said on every page this long before
MORE = 1800.0  # what one press of the bar adds
#: What the form offers, in minutes; 0: no end, or no time for the downloads.
LENGTHS = (30, 60, 120, 240, 480, 1440, 0)
GRACES = (0, 15, 30, 60, 120, 240)
USUAL = 60
#: When people are told, in minutes before the start. SOONEST: as soon as it is planned; empty: never.
SOONEST = str(int(FURTHEST // 60))
WARNINGS = {str(WARN // 60): "A day before", "60": "An hour before", SOONEST: "As soon as it is planned", "": "Never"}


@dataclass(frozen=True, slots=True)
class Bar:
    """The maintenance as the pages say it."""

    window: Window
    active: bool
    late: bool  # its end is past, and it waits for somebody
    soon: bool  # under way, or planned for soon: every page says it

    @property
    def mark(self) -> str:
        """Another one as soon as the bar would read otherwise."""
        one = self.window
        return f"{one.id}-{one.start:.0f}-{one.end or 0:.0f}-{one.resume:d}{self.active:d}{self.late:d}{self.soon:d}"


def bar(keeper: Keeper | None) -> Bar | None:
    """The one there is, under way or planned."""
    window = keeper.window if keeper is not None else None
    if keeper is None or window is None:
        return None
    now = keeper.clock()
    active = window.active(now)
    late = active and window.end is not None and window.end <= now
    return Bar(window, active, late, active or window.start - now <= SOON)


def words(text: Text | None, lang: str) -> str:
    """The operator's words, in the language of a page or the nearest there is."""
    return in_language(text, language_of(text, [lang], "en")) if text else ""


def filled(window: Window | None, active: bool, now: float, lang: str) -> dict[str, str]:
    """The form as it opens: the usual choices, or those of the maintenance there is."""
    if window is None:
        return {"lasts": str(USUAL), "resume": "1", "grace": str(GRACE // 60), "warn": str(WARN // 60), "spoken": lang}
    texts = window.text if isinstance(window.text, dict) else {lang: window.text or ""}
    spoken = lang if lang in texts else next(iter(texts))
    lasts = "0" if window.end is None else "keep"
    if window.end is not None and active and window.end <= now:
        lasts = str(USUAL)  # its end is past: another is to be chosen
    elif window.end is not None and not active and (window.end - window.start) / 60 in LENGTHS:
        lasts = f"{(window.end - window.start) / 60:.0f}"
    start = datetime.fromtimestamp(window.start, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "leaves": "later",
        "at": start,
        "lasts": lasts,
        "resume": "1" if window.resume else "",
        "grace": str(window.grace // 60),
        "warn": str(window.warn // 60) if window.warn is not None else "",
        "spoken": spoken,
        "text": texts[spoken],
        **{f"text-{code}": told for code, told in texts.items() if code != spoken},
    }


def warnings(form: Mapping[str, str]) -> dict[str, str]:
    """The choices of when people are told; one the API or the command line gave is a length."""
    given = form.get("warn", "")
    return WARNINGS if given in WARNINGS else {given: "", **WARNINGS}


def _number(given: str) -> int:
    if not (given.isascii() and given.isdigit() and len(given) <= 5):
        raise ComposeError("Choose one of the lengths.", "lasts")
    return int(given)


def _warning(given: str) -> int | None:
    if given and not (given.isascii() and given.isdigit() and int(given[:7]) * 60 <= FURTHEST and len(given) <= 6):
        raise ComposeError("Choose one of the lengths.", "warn")
    return int(given) * 60 if given else None


def _text(fields: Mapping[str, str]) -> Text | None:
    """One text for everybody, unless there is one in another language."""
    spoken = fields.get("spoken", "")
    if spoken not in LANGUAGES:
        spoken = "en"
    texts = {code: fields.get(f"text-{code}", "") for code in LANGUAGES if code != spoken}
    texts = {code: " ".join(told.split()) for code, told in {spoken: fields.get("text", ""), **texts}.items()}
    for code, told in texts.items():
        if printable(told, NAME) != told:
            field = "text" if code == spoken else f"text-{code}"
            raise ComposeError("This text is too long: a sentence or two is enough.", field)
    texts = {code: told for code, told in texts.items() if told}
    return texts.get(spoken) if set(texts) <= {spoken} else texts


def asked(fields: Mapping[str, str], window: Window | None, now: float) -> dict[str, Any]:
    """What a form asks of `Keeper.plan`; ComposeError for what a person has to put right. `window`: the one it
    changes."""
    active = window is not None and window.active(now)
    start = None if active else outgoing.moment(fields, datetime.fromtimestamp(now, UTC))
    end, lasts, given = None, None, fields.get("lasts", "")
    if given == "keep" and window is not None and window.end is not None:
        if not active:
            lasts = window.end - window.start
        elif window.end > now:
            end = window.end
        else:
            raise ComposeError("Its end is past: choose another.", "lasts")
    elif minutes := _number(given):
        lasts = minutes * 60.0
    return {
        "start": start,
        "end": end,
        "lasts": lasts,
        "resume": fields.get("resume") == "1",
        "grace": _number(fields.get("grace", "")) * 60,
        "text": _text(fields),
        "warn": _warning(fields.get("warn", "")),
    }
