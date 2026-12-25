# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a console does with a message's words, for the preview (templates/_preview.html, docs/message-preview.md): which
of them can be bold, and how much of a long text the list shows. boreale-kit has the same rules in ``message_view.cpp``
and ``rich_message.cpp``: change both."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

#: The lines of the list's excerpt, without an image and with one, and the signs a line holds.
LINES, LINES_UNDER, COLUMNS = 9, 5, 62
#: The most a notification says of a message.
BRIEF = 120

# The console's text font has one weight. What is bold takes the titles' face, which draws Latin, Greek and Cyrillic: a
# text with one letter of another script is drawn whole in the text font.
_OTHER = re.compile(r"(?![\u0000-\u052f\u1c80-\u1c8f\u1d00-\u1fff\ua640-\ua69f\ua720-\ua7ff\uab30-\uab6f])[^\W\d_]")
_WIDE = re.compile(
    "[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe6f\uff00-\uff60\U0001f300-\U0001faff"
    "\U00020000-\U0003ffff]"
)


def bold(text: str) -> bool:
    """Whether the console has a bold face for all of it."""
    return _OTHER.search(text) is None


def _columns(text: str) -> int:
    return len(text) + len(_WIDE.findall(text))


def _lines(text: str) -> int:
    return sum(max(1, -(-_columns(line) // COLUMNS)) for line in text.split("\n"))


def _shortened(runs: Sequence[Mapping[str, Any]], most: int) -> list[dict[str, Any]]:
    """The runs up to so many lines, then “…”."""
    left, used, out = most * COLUMNS - 1, 0, []
    for run in runs:
        end = 0
        for letter in run["text"]:
            used += COLUMNS - used % COLUMNS if letter == "\n" else _columns(letter)
            if used > left:
                break
            end += 1
        if end:
            out.append({**run, "text": run["text"][:end]})
        if end < len(run["text"]):
            break
    out = out or [{"text": ""}]
    out[-1]["text"] = out[-1]["text"].rstrip() + "…"
    return out


def excerpt(blocks: Sequence[Mapping[str, Any]], pictured: bool) -> tuple[list[dict[str, Any]], bool]:
    """What the list shows of a message, and whether some of it is left out."""
    left = LINES_UNDER if pictured else LINES
    out: list[dict[str, Any]] = []

    def kept(all_runs: Sequence[Sequence[Mapping[str, Any]]]) -> Iterator[list[dict[str, Any]]]:
        nonlocal left
        for runs in all_runs:
            if left <= 0:
                left = -1
                return
            needed = _lines("".join(r["text"] for r in runs))
            yield _shortened(runs, left) if needed > left else [dict(r) for r in runs]
            left = -1 if needed > left else left - needed

    for block in blocks:
        if block["kind"] == "list":
            if items := [{"runs": runs} for runs in kept([item["runs"] for item in block["items"]])]:
                out.append({"kind": "list", "items": items})
        else:
            out.extend({"kind": block["kind"], "runs": runs} for runs in kept([block["runs"]]))
        if left < 0:
            return out, True
    return out, False
