# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How the search boxes read what a person types: without case nor accents, and every word somewhere, in any order."""

from __future__ import annotations

import unicodedata

MAX = 100  # characters: nobody types more in a search box


def plain(text: str) -> str:
    """For comparing: `reseau` finds `Réseau`."""
    if text.isascii():
        return text.lower()
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def words(asked: str) -> list[str]:
    return plain(asked[:MAX]).split()


def rank(name: str, asked: list[str]) -> int | None:
    """How well a name (already `plain`) answers these words: the lower the better, None when one is missing."""
    if not asked or not all(word in name for word in asked):
        return None
    whole = " ".join(asked)
    if name == whole:
        return 0
    if name.startswith(whole):
        return 1
    return 2 if f" {asked[0]}" in f" {name}" else 3
