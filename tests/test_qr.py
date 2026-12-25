"""The QR code of an invitation: the same modules as the specification's own tool, and a path that draws them."""

from __future__ import annotations

import hashlib
import re

import pytest

from lantern_bridge import qr

#: What the specification's own ``tools/qr.py`` (not in every checkout) draws for a text of each length, the most each
#: version holds and one more: the beginning of the SHA-256 of its rows.
_DRAWN = {
    1: "689fa96c52ebe1c8",
    14: "70cacacb2210c01c",
    15: "4ff5a80975b1b526",
    26: "b65e0b76a209bff7",
    42: "d60d2d354accfa5a",
    62: "b1a06b0957a27a4c",
    84: "3929e2c6002f6d78",
    106: "99a3ccb47ed5c215",
    122: "d79ecf6e1cca78e3",
    152: "ce69efdb1a16ee8a",
    180: "fdec1a09bf16acbd",
    213: "c2347a446d9441be",
}


@pytest.mark.parametrize("length", _DRAWN)
def test_every_size_is_the_code_of_the_specification(length: int) -> None:
    text = ("https://bridge.example.org/pair?invitation=ABCD-EFGH&spki=" + "3f9a1c07" * 30)[:length]
    rows = "|".join("".join("#" if dark else "." for dark in row) for row in qr.modules(text))
    assert hashlib.sha256(rows.encode()).hexdigest()[:16] == _DRAWN[length]


def test_the_path_draws_the_dark_modules_inside_a_quiet_zone() -> None:
    text = "http://bridge.lan:8080/pair?invitation=ABCD-EFGH-JKLM-NPQR"
    code, grid = qr.draw(text), qr.modules(text)
    assert code is not None
    margin = (code.size - len(grid)) // 2
    assert margin == 4
    drawn = {
        (int(y) - margin, int(x) - margin + i)
        for x, y, wide in re.findall(r"M(\d+)[ ,](\d+)h(\d+)", code.path)
        for i in range(int(wide))
    }
    assert drawn == {(r, c) for r, row in enumerate(grid) for c, dark in enumerate(row) if dark}


def test_a_text_too_long_has_no_code() -> None:
    assert qr.draw("x" * 214) is None
    with pytest.raises(ValueError, match="do not fit"):
        qr.modules("x" * 214)
