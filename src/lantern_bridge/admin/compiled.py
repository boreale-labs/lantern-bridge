# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The templates of the pages, compiled once for the life of the program.

To compile one takes longer than to draw it: the first person to open a page would wait for that, again after each
change of the settings, which makes the pages anew. What was compiled is kept here, in memory only, and `warm` compiles
all of it ahead when the bridge starts.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from types import CodeType

from jinja2 import BytecodeCache, Environment
from jinja2.bccache import Bucket

log = logging.getLogger("lantern_bridge.admin")
_PAUSE = 0.02  # seconds between two templates: who asks for something meanwhile comes first


class _Kept(BytecodeCache):
    def __init__(self) -> None:
        self._held: dict[str, tuple[str, CodeType]] = {}  # by template: what its text was, and its code

    def load_bytecode(self, bucket: Bucket) -> None:
        held = self._held.get(bucket.key)
        if held is not None and held[0] == bucket.checksum:
            bucket.code = held[1]

    def dump_bytecode(self, bucket: Bucket) -> None:
        if bucket.code is not None:
            self._held[bucket.key] = (bucket.checksum, bucket.code)


KEPT = _Kept()


def warm(env: Environment, *, wait: Callable[[float], object] = time.sleep) -> None:
    """Compiles every template of these pages that nobody opened yet."""
    # Of the pages of the administration, the accounts only take the parts (`shared/_…`)
    for name in env.list_templates(filter_func=lambda name: name.startswith("shared/_") or "/" not in name):
        env.get_template(name)
        wait(_PAUSE)


def ahead(*envs: Environment) -> None:
    """The same in a thread of its own; a page asked for before its turn is compiled for who asks, as ever."""

    def work() -> None:
        try:
            for env in envs:
                warm(env)
        except Exception:
            log.exception("the pages could not be prepared: each is when it is first opened")

    threading.Thread(target=work, name="lantern-bridge-pages", daemon=True).start()
