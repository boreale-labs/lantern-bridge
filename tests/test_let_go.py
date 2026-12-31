# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A bridge a test made is freed after it: the suite makes thousands in the same processes."""

from __future__ import annotations

import gc
import logging
import weakref
from pathlib import Path

from lantern.uid import new_uid

from forgetting import forget_endpoints
from lantern_bridge.app import make_app
from lantern_bridge.config import Config


def test_a_bridge_nothing_holds_is_freed(tmp_path: Path) -> None:
    app = make_app(Config(uid=new_uid()), tmp_path, run=False)
    runtime = weakref.ref(app.state.runtime)
    del app
    logging.getLogger("lantern_bridge").handlers.clear()
    forget_endpoints()
    gc.collect()
    assert runtime() is None
