# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What stands in for `lantern_bridge.sight.Limit` where a test only says that everything is hidden, or nothing."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Hidden:
    everything: bool

    @property
    def key(self) -> str:
        return str(self.everything)

    def hides(self, _title_id: str) -> bool:
        return self.everything

    def shows_part(self, _title_id: str, _part: str) -> bool:
        return True
