# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
from __future__ import annotations

import pytest

from lantern_bridge import outbox


@pytest.fixture(autouse=True)
def _at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A message leaves as it is sent, without the seconds to cancel it: test_outbox.py puts them back."""
    monkeypatch.setattr(outbox, "HOLD", 0.0)
