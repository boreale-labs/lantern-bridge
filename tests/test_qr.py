"""The QR code of an invitation: the same modules as the specification's own tool, and a path that draws them."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

from lantern_bridge import qr


def _tool() -> ModuleType:
    where = Path(__file__).parents[1] / "sdk" / "spec" / "tools" / "qr.py"
    spec = importlib.util.spec_from_file_location("spec_qr", where)
    assert spec is not None and spec.loader is not None
    tool = importlib.util.module_from_spec(spec)
    sys.modules["spec_qr"] = tool
    spec.loader.exec_module(tool)
    return tool


def test_every_size_is_the_code_of_the_specification() -> None:
    tool = _tool()
    for length in (1, 14, 15, 26, 42, 62, 84, 106, 122, 152, 180, 213):  # the most each version holds, and one less
        text = ("https://bridge.example.org/pair?invitation=ABCD-EFGH&spki=" + "3f9a1c07" * 30)[:length]
        assert [list(map(bool, row)) for row in qr.modules(text)] == [list(map(bool, r)) for r in tool.modules(text)]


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
