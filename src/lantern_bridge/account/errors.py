# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the accounts' file refuses with, where every module can name it without loading the pages."""

from __future__ import annotations


class PeopleSchemaError(RuntimeError):
    """``people.json`` comes from a newer version, or cannot be read; it is left exactly as it is."""
