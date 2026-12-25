# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The load test of the network side (tools/fleet_bench.py): what its budget refuses."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from lantern.ed25519 import backend

TOOLS = Path(__file__).resolve().parent.parent / "tools"


@pytest.fixture(scope="module")
def bench() -> Any:
    spec = importlib.util.spec_from_file_location("fleet_bench", TOOLS / "fleet_bench.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["fleet_bench"] = module  # its dataclass looks for it there
    spec.loader.exec_module(module)
    return module


def test_the_budget_passes_what_was_measured_and_names_what_is_out(bench: Any) -> None:
    budget = json.loads((TOOLS / "fleet-budget.json").read_text(encoding="utf-8"))
    measured = {tier: {**budget["measured"][tier], "errors": 0} for tier in budget["tiers"]}
    assert bench.outside(measured, budget) == []
    measured["2000/150"] |= {"mb_s": 200, "errors": 3}
    assert bench.outside(measured, budget) == [
        "2000/150 errors: 3 > 0",
        "2000/150 sends 42% of what 100/15 does, less than 60%",
    ]
    measured["100/15"]["mb_s"] = 100
    assert "100/15 mb_s: 100 < 160" in bench.outside(measured, budget)


def test_the_budget_names_the_page_that_is_too_slow(bench: Any) -> None:
    budget = json.loads((TOOLS / "fleet-budget.json").read_text(encoding="utf-8"))
    tiers = {tier: {**budget["measured"][tier], "errors": 0} for tier in budget["tiers"]}
    pages = {"/devices": {"ms": 160.0, "console_waits_ms": 30.0}, "/": {"ms": 4259.0, "console_waits_ms": 1500.0}}
    assert bench.outside(tiers, budget, pages) == ["page / ms: 4259 > 2000", "page / console_waits_ms: 1500 > 1000"]


def test_the_signatures_are_checked_by_compiled_code() -> None:
    assert backend() == "cryptography"
