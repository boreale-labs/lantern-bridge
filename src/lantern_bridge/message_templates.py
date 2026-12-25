# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The templates a message may start from: four the bridge comes with, and those the administrators keep.

The four are texts of the pages, so each operator reads them in their own language. One that is changed is kept like the
others, under the same key, and no longer follows the language. A template holds what is written and how it is shown:
never who receives it, when it leaves, nor an image.

``message-templates.json`` (0600, ``schema`` 1) is in the backup. A file of a newer schema, or one that cannot be read,
counts as absent and is never written over; the keys this version does not know are kept when it writes.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("lantern_bridge.message_templates")

FILE = "message-templates.json"
SCHEMA = 1
MOST = 50
NAME = 60
_FIELDS = re.compile(
    r"title|body|escaped|level|display|days|author"
    r"|action[1-3](_(label|answer[1-4]|open_screen|open_title|get_title|open_homebrew|link))?"
)
#: A place to fill in, as the templates below write them: still there, the page says so before the message leaves.
PLACE = re.compile(r"\[[^\[\]\n]{1,40}\]")

#: Name, then the fields of the form; the texts are translated by the page, the rest is as the form sends it.
BUILT_IN: dict[str, tuple[str, dict[str, str], dict[str, str]]] = {
    "update": (
        "Update",
        {
            "title": "An update is available",
            "body": "**[Name of the game]** has a new version.\n\n- [What it brings]\n- [What it fixes]",
        },
        {"display": "brief"},
    ),
    "outage": (
        "Planned outage",
        {
            "title": "The server stops for a while",
            "body": "It will be off **[day]**, from **[start]** to **[end]**.\n\n"
            "Finish your downloads before, or start them again after.",
        },
        {"display": "banner", "days": "1", "level": "important"},
    ),
    "question": (
        "Question",
        {
            "title": "What do you think?",
            "body": "[Your question]",
            "action1_answer1": "Yes",
            "action1_answer2": "No",
        },
        {"display": "brief", "action1": "answer"},
    ),
    "welcome": (
        "Welcome",
        {
            "title": "Welcome!",
            "body": "Your account is ready.\n\n- Open the library to see the games of this server.\n"
            "- Write here if something does not work.",
        },
        {"display": "brief"},
    ),
}


@dataclass(frozen=True, slots=True)
class Template:
    key: str
    name: str
    fields: Mapping[str, str]
    built_in: bool = False  # as the bridge comes with it


class Templates:
    """``message-templates.json``. Safe to share between threads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.usable = True
        self._document: dict[str, Any] = {"schema": SCHEMA}
        try:
            found = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            log.warning("%s cannot be read (%s): it is left as it is", path.name, type(error).__name__)
            self.usable = False
            return
        schema = found.get("schema") if isinstance(found, dict) else None
        if isinstance(schema, bool) or not isinstance(schema, int) or not 1 <= schema <= SCHEMA:
            log.warning("%s is of another version: it is left as it is", path.name)
            self.usable = False
            return
        self._document = found

    def _held(self) -> list[dict[str, Any]]:
        rows = self._document.get("templates")
        return [r for r in rows if _right(r)] if isinstance(rows, list) else []

    def _hidden(self) -> list[str]:
        found = self._document.get("hidden")
        return [k for k in found if isinstance(k, str)] if isinstance(found, list) else []

    def every(self, tr: Callable[..., str]) -> list[Template]:
        """The bridge's own first, in their order, then the others by name."""
        with self._lock:
            held = {r["key"]: Template(r["key"], r["name"], dict(r["fields"])) for r in self._held()}
            hidden = self._hidden()
        first = [
            held.pop(key)
            if key in held
            else Template(key, tr(name), {k: tr(v) for k, v in texts.items()} | how, built_in=True)
            for key, (name, texts, how) in BUILT_IN.items()
            if key not in hidden
        ]
        return first + sorted(held.values(), key=lambda t: t.name.casefold())

    def get(self, key: str, tr: Callable[..., str]) -> Template | None:
        return next((t for t in self.every(tr) if t.key == key), None)

    @property
    def changed(self) -> bool:
        """Whether one of the bridge's own was changed or removed."""
        with self._lock:
            return bool(self._hidden()) or any(r["key"] in BUILT_IN for r in self._held())

    def keep(self, name: str, fields: Mapping[str, str], tr: Callable[..., str]) -> str | None:
        """Keeps a template, in place of the one of the same name; why not, or None."""
        name = " ".join(name.split())[:NAME]
        if not name:
            return "Give the template a name."
        with self._lock:
            same = next((t for t in self.every(tr) if t.name.casefold() == name.casefold()), None)
            rows = self._held()
            if same is None and len(rows) >= MOST:
                return "There are too many templates: remove some first."
            row = {
                "key": same.key if same is not None else secrets.token_urlsafe(9),
                "name": name,
                "fields": {k: v for k, v in fields.items() if v and _FIELDS.fullmatch(k)},
            }
            old = next((r for r in rows if r["key"] == row["key"]), {})
            return self._write([r for r in rows if r["key"] != row["key"]] + [{**old, **row}], self._hidden())

    def remove(self, key: str) -> str | None:
        with self._lock:
            hidden = self._hidden()
            if key in BUILT_IN and key not in hidden:
                hidden.append(key)
            return self._write([r for r in self._held() if r["key"] != key], hidden)

    def restore(self) -> str | None:
        """The bridge's own, as it comes with them; the others stay."""
        with self._lock:
            return self._write([r for r in self._held() if r["key"] not in BUILT_IN], [])

    def _write(self, rows: list[dict[str, Any]], hidden: list[str]) -> str | None:
        if not self.usable:
            return "The templates cannot be changed: the log of the bridge says why."
        document = {**self._document, "schema": SCHEMA, "templates": rows, "hidden": hidden}
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(document, handle, indent=2, ensure_ascii=False)
            tmp.replace(self.path)
        except OSError as error:
            log.warning("%s could not be written: %s", self.path.name, type(error).__name__)
            return "The templates cannot be changed: the log of the bridge says why."
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
        self._document = document
        return None


def _right(row: object) -> bool:
    return (
        isinstance(row, dict)
        and isinstance(row.get("key"), str)
        and isinstance(row.get("name"), str)
        and isinstance(row.get("fields"), dict)
        and all(isinstance(v, str) for v in row["fields"].values())
    )
