# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an administrator's form holds of a message beyond its text (Lantern spec § 5.9): how it is read, and how a page
shows it.

The text is typed with three marks: ``# `` before a heading, ``- `` before an item of a list, ``**`` around what is
bold. It becomes the blocks of the specification, whose plain text is the message's ``body``: an app that does not know
the blocks shows it whole. A text without any mark goes as it is, with no blocks. The visual editor of the pages writes
these marks itself, with a backslash before a sign the person typed for what it is (the field ``escaped`` says so).

A form that is not right raises ``ComposeError`` with one of the fixed texts of the pages, translated there, and the
field it is about. ``look()`` reads the same form while it is being written: what can be shown of it, and all that is
missing.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from lantern.messages import IMAGE_LIMIT, SCREENS, link_host, plain_rich
from lantern.server import LanternApp
from lantern.server.http import ProblemError
from lantern.server.message_parts import BUTTONS, ENDED, LABEL, MessageParts, read_rich

from lantern_bridge.catalog import Catalog, TitleInfo, search
from lantern_bridge.library import Projection

#: The most a form with an image may weigh: its base64, each sign of which may take three bytes.
FORM_LIMIT = IMAGE_LIMIT * 4 + 65536
DAYS = ("", "1", "7", "30")
#: The words of each choice of the form, in the order it shows them (English, translated by the page).
LEVEL_NAMES = {
    "quiet": "Quiet: in the list, not counted as unread",
    "info": "Normal: counted as unread",
    "important": "Important: stays first until it is read",
}
DISPLAY_NAMES = {
    "list": "In the list only",
    "brief": "Brief notification",
    "banner": "Banner on the app's home",
    "poster": "Full screen, when the app opens",
}
#: The same ways to be shown, on the cards of the form: a name, then what happens.
DISPLAY_CARDS = {
    "list": ("List", "Waits in the list of messages"),
    "brief": ("Notification", "Shows for a moment, then waits in the list"),
    "banner": ("Banner", "Stays on the app's home until it is closed"),
    "poster": ("Full screen", "Opens once, when the app starts"),
}
LEVEL_CARDS = {
    "quiet": ("Quiet", "Counts nowhere and alerts nobody."),
    "info": ("Normal", "Counts as unread."),
    "important": ("Important", "Counts as unread, and stays first until it is read."),
}
DAY_NAMES = {"": "No end", "1": "1 day", "7": "7 days", "30": "30 days"}
ACTION_NAMES = {
    "open_screen": "Open a screen of the app",
    "answer": "Ask a question",
    "open_title": "Show a game",
    "get_title": "Offer a game or an update",
    "open_homebrew": "Show a homebrew",
    "link": "Show a link as a QR code",
}
#: The most answers a question of the form offers.
ANSWERS = 4
SCREEN_NAMES = {
    "updates": "See the updates",
    "downloads": "See the downloads",
    "requests": "See the requests",
    "account": "See my account",
    "telemetry": "See what my console shares",
}
#: The screens the account's own pages have too, and where.
OWN_SCREENS = {"account": "/account", "requests": "/account/requests", "telemetry": "/account/telemetry"}

NOT_AN_IMAGE = "This image cannot be used: choose a PNG or a JPEG that is not animated."
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_HEADING = re.compile(r"#{1,3} +(\S.*)")
_ITEM = re.compile(r"[-*•] +(\S.*)")
_TITLE_ID = re.compile(r"(?:^|\[)([0-9A-Fa-f]{16})\]?\s*$")
_LAST = re.compile(r"\[([^\[\]]+)\]\s*$")
_SHA256 = re.compile(r"[0-9a-f]{64}")


#: A sign written for what it is, and what stands for it while the marks are read: code points no text holds.
_ESCAPED = re.compile(r"\\([\\#*•-])")
_SIGNS = "\\#*•-"
_HIDE = {sign: chr(0xFDD0 + n) for n, sign in enumerate(_SIGNS)}
_SHOW = str.maketrans({stand: sign for sign, stand in _HIDE.items()})
_NOBODY = str.maketrans(dict.fromkeys(_HIDE.values()))


class ComposeError(ValueError):
    """The form is not right; the message is one of the pages' fixed texts. `field`: the part of the form concerned."""

    def __init__(self, text: str, field: str = "") -> None:
        super().__init__(text)
        self.field = field


# -- the text ----------------------------------------------------------------------------


def _runs(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for place, part in enumerate(_BOLD.split(text)):  # one part in two was between two marks
        if part:
            run: dict[str, Any] = {"text": part.translate(_SHOW)}
            out.append({**run, "bold": True} if place % 2 else run)
    return out


def typed_text(fields: Mapping[str, str]) -> str:
    """The text of a form, its signs that are no marks (``escaped``) put aside: `blocks` gives them back."""
    body = fields.get("body", "").replace("\r\n", "\n").replace("\r", "\n").translate(_NOBODY).strip()
    return _ESCAPED.sub(lambda found: _HIDE[found[1]], body) if fields.get("escaped") else body


def read_blocks(text: str, title: str = "") -> list[dict[str, Any]]:
    """The blocks of a typed text, under `title` when there is one."""
    out: list[dict[str, Any]] = [{"kind": "heading", "runs": [{"text": title}]}] if title else []
    lines: list[str] = []
    items: list[dict[str, Any]] = []

    def close() -> None:
        if lines:
            out.append({"kind": "paragraph", "runs": _runs("\n".join(lines))})
            lines.clear()
        if items:
            out.append({"kind": "list", "items": [*items]})
            items.clear()

    for line in (line.rstrip() for line in text.split("\n")):
        heading, item = _HEADING.fullmatch(line), _ITEM.fullmatch(line.lstrip())
        if heading is not None:
            close()
            out.append({"kind": "heading", "runs": _runs(heading[1])})
        elif item is not None:
            if lines:
                close()
            items.append({"runs": _runs(item[1])})
        elif not line:
            close()
        else:
            if items:
                close()
            lines.append(line)
    close()
    return out


def blocks(text: str, title: str = "") -> list[dict[str, Any]] | None:
    """The same; None when the text has no mark at all and no title."""
    out = read_blocks(text, title)
    marked = any(b["kind"] != "paragraph" or any(r.get("bold") for r in b["runs"]) for b in out)
    return out if marked else None


# -- the buttons -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Shelf:
    """What a button may open: the games and the homebrew this server offers now."""

    lantern: LanternApp
    projection: Projection
    catalog: Callable[[], Catalog]

    def game(self, typed: str) -> tuple[TitleInfo, str]:
        """The game a field names by its id or by that of an update or a DLC, and that id."""
        if (found := _TITLE_ID.search(typed.strip())) is not None:
            ident = found[1].upper()
            for title in self.catalog().titles.values():
                known = title.title_id == ident or any(f.app_id == ident and f.served for f in title.files)
                if known and self.projection.title(title.title_id) is not None:
                    return title, ident
        raise ComposeError("Choose a game this server offers, from the list.")

    def homebrew(self, typed: str) -> str:
        found = _LAST.search(typed)
        ident = found[1] if found is not None else typed.strip()
        if self.lantern.homebrew_named("switch", ident) is None:
            raise ComposeError("Choose a homebrew this server offers, from the list.")
        return ident

    def name(self, action: Mapping[str, Any]) -> str:
        """The name of what a button opens; its id for one the library no longer has."""
        if ident := action.get("homebrew"):
            entry = self.lantern.homebrew_named(str(action.get("platform")), ident)
            return entry.name if entry is not None else str(ident)
        ident = str(action.get("title_id"))
        sheet = self.projection.title(ident)
        return (sheet.name if sheet is not None else None) or ident

    def find(self, kind: str, typed: str, tr: Callable[..., str]) -> list[str]:
        """What a field of the form suggests for the text typed so far: each a name, then its id in brackets."""
        if kind == "open_homebrew":
            needle = typed.strip().lower()
            held = self.lantern.library.homebrew(()) if "homebrew" in self.lantern.library.families else ()
            named = sorted(f"{h.name} [{h.id}]" for h in held if needle in f"{h.name} {h.id}".lower())
            return named[:12]
        out = []
        for title in search(self.catalog(), q=typed[:100], per_page=8).titles:
            if self.projection.title(title.title_id) is None:
                continue
            out.append(f"{title.name} [{title.title_id}]")
            if kind == "get_title":
                kinds = {"update": tr("update"), "dlc": tr("DLC")}
                more = {f.app_id: kinds[f.type] for f in title.files if f.served and f.type in kinds}
                out.extend(f"{title.name}, {what} [{ident}]" for ident, what in sorted(more.items()))
        return out[:24]


def _label(text: str) -> str:
    text = " ".join(text.split())
    if len(text.encode()) > LABEL:
        raise ComposeError("The words of a button are too long.")
    return text


def _action(kind: str, value: str, label: str, answers: Iterable[str], shelf: Shelf) -> dict[str, Any]:
    if kind == "open_screen":
        if value not in SCREENS:
            raise ComposeError("Choose a screen from the list.")
        return {"kind": kind, "screen": value}
    if kind == "answer":
        choices = [_label(c) for c in answers if c.strip()]
        if not 2 <= len(choices) <= 4 or len(set(choices)) != len(choices):
            raise ComposeError("Give at least two different answers.")
        return {"kind": kind, "choices": [{"id": f"c{n}", "label": c} for n, c in enumerate(choices, 1)]}
    if kind == "link":
        if link_host(value) is None:
            raise ComposeError("A link is a whole https:// address, with no password in it.")
        return {"kind": kind, "url": value, **({"label": _label(label)} if label.strip() else {})}
    if kind == "open_homebrew":
        return {"kind": kind, "platform": "switch", "homebrew": shelf.homebrew(value)}
    title, ident = shelf.game(value)
    out = {"kind": kind, "platform": "switch", "title_id": title.title_id}
    return {**out, "app_id": ident} if kind == "get_title" and ident != title.title_id else out


def _button(n: int, fields: Mapping[str, str], offered: Iterable[str], shelf: Shelf) -> dict[str, Any] | None:
    """The button of a row of the form: ``action1`` its kind, ``action1_<kind>`` what it needs, ``action1_label`` a
    link's words, ``action1_answer1`` to ``4`` the answers of a question. None for a row without a kind."""
    kind, row = fields.get(f"action{n}", ""), f"action{n}"
    if not kind:
        return None
    if kind not in offered or kind not in ACTION_NAMES:
        raise ComposeError("Choose a button from the list.", row)
    answers = [fields.get(f"{row}_answer{k}", "") for k in range(1, ANSWERS + 1)]
    try:
        return _action(kind, fields.get(f"{row}_{kind}", "").strip(), fields.get(f"{row}_label", ""), answers, shelf)
    except ComposeError as error:
        raise ComposeError(str(error), row) from error


def read_actions(
    fields: Mapping[str, str], offered: Iterable[str], shelf: Shelf, wrong: list[ComposeError] | None = None
) -> list[dict[str, Any]]:
    """The buttons of a form. `wrong`: takes what is not right in place of the first one being raised."""
    out: list[dict[str, Any]] = []
    for n in range(1, BUTTONS + 1):
        try:
            action = _button(n, fields, offered, shelf)
            if action is None:
                continue
            if action["kind"] == "answer" and any(a["kind"] == "answer" for a in out):
                raise ComposeError("A message asks one question at most.", f"action{n}")
            out.append(action)
        except ComposeError as error:
            if wrong is None:
                raise
            wrong.append(error)
    return out


# -- the whole form ------------------------------------------------------------------------


def keep_image(lantern: LanternApp, fields: dict[str, str]) -> None:
    """Keeps the image a form brings as base64 (``image_data``), and names it in ``image`` in its place: a form given
    back with an error keeps its image, and one never sent is erased by the server within a day or so."""
    data = fields.pop("image_data", "")
    if fields.pop("no_image", ""):
        fields.pop("image", None)
        return
    if data:
        try:
            fields["image"] = lantern.keep_message_image(base64.b64decode(data, validate=True))
        except (ProblemError, binascii.Error, ValueError) as error:
            raise ComposeError(NOT_AN_IMAGE, "image") from error


def _text(fields: Mapping[str, str], offered: MessageParts) -> dict[str, Any]:
    body = typed_text(fields)
    if offered.rich:
        rich = blocks(body, " ".join(fields.get("title", "").split()))
        if rich is not None:
            body = plain_rich(rich) or ""
            try:
                read_rich([*rich], offered.rich, body)
            except ValueError as error:
                raise ComposeError("Too much formatting for one message: shorten it.", "body") from error
            return {"body": body, "rich": rich}
    return {"body": body.translate(_SHOW)}


def _manner(fields: Mapping[str, str], offered: MessageParts) -> dict[str, Any]:
    """Its priority, until when it is shown, and how."""
    days, level = fields.get("days", ""), fields.get("level", "info")
    if days not in DAYS:
        raise ComposeError("Choose a duration from the list.", "days")
    if level not in offered.levels:
        raise ComposeError("Choose a priority from the list.", "level")
    end = datetime.now(UTC) + timedelta(days=int(days)) if days else None
    out: dict[str, Any] = {"level": level, "expires": end.strftime("%Y-%m-%dT%H:%M:%SZ") if end is not None else None}
    if offered.displays:
        display = fields.get("display", "brief")
        if display not in offered.displays:
            raise ComposeError("Choose how it is shown from the list.", "display")
        if level == "quiet":
            if display in ENDED:
                raise ComposeError(
                    "A quiet message stays in the list: choose another priority, or the list.", "display"
                )
            display = "list"
        if display in ENDED and end is None:
            raise ComposeError("A banner or a full screen needs an end: choose how long it is shown.", "days")
        out["display"] = display
    return out


def _image(fields: Mapping[str, str], offered: MessageParts) -> dict[str, Any]:
    if not offered.image or not (image := fields.get("image", "")):
        return {}
    if _SHA256.fullmatch(image) is None:
        raise ComposeError(NOT_AN_IMAGE, "image")
    return {"image": image}


def compose(fields: Mapping[str, str], offered: MessageParts, shelf: Shelf) -> dict[str, Any]:
    """What ``LanternApp.write_message()`` takes of a form, only of what this server offers now."""
    out = {
        **_text(fields, offered),
        "author": fields.get("author", "").strip() or None,
        **_manner(fields, offered),
        **_image(fields, offered),
    }
    if offered.actions and (actions := read_actions(fields, offered.actions, shelf)):
        out["actions"] = actions
    return out


# -- the form while it is being written ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Check:
    """A line of what the page says before anything is sent. `level`: ``todo`` what must be put right, ``warn`` what is
    worth knowing, ``ok``. `text` and `more` are fixed texts, `name` what `text` names, `field` the part concerned."""

    level: str
    text: str
    more: str = ""
    field: str = ""
    name: str = ""


@dataclass(frozen=True, slots=True)
class Look:
    """A form as far as it can be shown: `draft` what is right of it, `title` and `rest` its first words and the others
    on one line, as a line or a banner has them, `checks` what the page says of it."""

    draft: Mapping[str, Any]
    title: str
    rest: str
    checks: tuple[Check, ...]

    @property
    def size(self) -> int:
        return len(self.draft.get("body", "").encode())

    @property
    def empty(self) -> bool:
        return not self.draft.get("body")

    @property
    def headed(self) -> bool:
        """Whether it starts with a heading, which a full screen draws as its title."""
        rich = self.draft.get("rich")
        return isinstance(rich, list) and rich[0]["kind"] == "heading"


#: From this many signs, or lines, a text no longer fits a full screen (docs/message-preview.md).
_LONG, _TALL = 480, 9


def look(fields: Mapping[str, str], offered: MessageParts, shelf: Shelf, size: int) -> Look:
    """Reads a form that may be half written. `size`: the most bytes a message's text may have."""
    wrong: list[ComposeError] = []
    draft: dict[str, Any] = {}
    for part in (_text, _manner, _image):
        try:
            draft |= part(fields, offered)
        except ComposeError as error:
            wrong.append(error)
    if offered.actions:
        draft["actions"] = read_actions(fields, offered.actions, shelf, wrong)
    body = str(draft.get("body", ""))
    draft["author"] = fields.get("author", "").strip() or None
    if not body and not any(e.field == "body" for e in wrong):
        wrong.insert(0, ComposeError("Write a title or a text first.", "body"))
    if len(body.encode()) > size:
        wrong.insert(0, ComposeError("The message is too long.", "body"))
    lines = [line.strip().removeprefix("- ") for line in body.split("\n") if line.strip()]
    checks = [Check("todo", str(e), field=e.field) for e in wrong]
    if not wrong:
        checks.append(Check("ok", "Ready to send"))
    if draft.get("display") == "poster":
        checks.append(
            Check(
                "warn",
                "A full screen needs each person's agreement",
                "Whoever did not give it sees a banner instead.",
            )
        )
        if len(body) > _LONG or len(lines) > _TALL:
            checks.append(Check("warn", "This is long for a full screen", "People have to scroll to read it all."))
    for action in draft.get("actions", ()):
        if action["kind"] == "get_title":
            checks.append(
                Check(
                    "warn",
                    "PlayGuard does not show “Get {name}”",
                    "It downloads nothing. Say it in the text too.",
                    name=shelf.name(action),
                )
            )
    return Look(draft, lines[0] if lines else "", " ".join(lines[1:]), tuple(checks))


# -- how a page shows what a message holds ---------------------------------------------------


def shown_actions(actions: Iterable[Mapping[str, Any]], tr: Callable[..., str], shelf: Shelf) -> list[dict[str, Any]]:
    """The buttons of a message as a page says them: `text` its words, `hint` where a link leads."""
    out = []
    for action in actions:
        kind = action["kind"]
        row: dict[str, Any] = {"kind": kind, "text": "", "hint": ""}
        if kind == "open_screen":
            row.update(screen=action["screen"], text=tr(SCREEN_NAMES.get(action["screen"], "Open a screen of the app")))
        elif kind == "answer":
            row.update(choices=action["choices"], chosen=action.get("chosen"))
        elif kind == "link":
            host = link_host(action["url"]) or ""
            row.update(url=action["url"], text=action.get("label") or tr("Open the link"), hint=host)
        else:
            words = "Get {name}" if kind == "get_title" else "See {name}"
            row["text"] = tr(words, name=action.get("name") or shelf.name(action))
        out.append(row)
    return out


def answers_of(lantern: LanternApp, message_id: str, actions: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Who answered what to a message that asks for it: `rows` of a choice and its accounts, `answered` of `total`."""
    asked = next((a for a in actions if a["kind"] == "answer"), None)
    if asked is None:
        return None
    try:
        users = {u.name: u for u in lantern.accounts.users()} if lantern.accounts is not None else {}
        # an account without the right to read messages cannot answer: it is not one that has yet to
        people = [p for p in lantern.message_recipients(message_id) if p.choice or "messages" in users[p.user].scopes]
    except ProblemError:  # erased meanwhile
        return None
    rows = [{"label": c["label"], "users": [p.user for p in people if p.choice == c["id"]]} for c in asked["choices"]]
    return {"rows": rows, "answered": sum(len(r["users"]) for r in rows), "total": len(people)}
