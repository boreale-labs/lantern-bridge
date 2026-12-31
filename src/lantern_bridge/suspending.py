# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Why an account or a console is suspended, until when, and whether its messages stay open (spec § 5.11): what the
pages and the command line are given, read once here; and what a suspended account may still do.

Whether an access is suspended is always `frozen` of an account or a device, never `state` nor `suspended`: a
suspension whose `until` has passed is lifted, though it stays kept as it was.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING

from lantern.server.accounts import Suspension, parse_time, utc
from lantern.server.app_common import REASON_SIZE, suspension_given

from lantern_bridge.actions import Refused

if TYPE_CHECKING:
    from lantern.server.accounts import Device, User

LANGUAGE_OF_NONE = "en"


def messages_open(user: User) -> bool:
    """Whether the account reads and writes its messages now: it holds the right, and no suspension closed them."""
    closed = user.frozen and user.suspension is not None and not user.suspension.messages
    return "messages" in user.scopes and not closed


def shown(found: User | Device) -> Suspension | None:
    """The suspension that holds now, `Suspension()` when nothing was said of it; None when there is none."""
    return (found.suspension or Suspension()) if found.frozen else None


def built(reason: str, until: str | None, messages: bool, language: str) -> Suspension:
    """A suspension from what somebody typed; Refused `suspension`, in words to translate. `until` is in UTC, as the
    protocol writes it."""
    reason = "\n".join(line.rstrip() for line in reason.replace("\r\n", "\n").split("\n")).strip()
    if len(reason.encode("utf-8", "replace")) > REASON_SIZE:
        raise Refused("suspension", "This reason is too long: a sentence or two is enough.")
    if until and Suspension(until=until).over():
        raise Refused("suspension", "Choose a time that is still to come.")
    given: dict[str, object] = {"messages": messages}
    if reason:
        given |= {"reason": reason, "language": language}
    if until:
        given["until"] = until
    try:
        return suspension_given(given)
    except Exception as error:  # a control character, or a time the protocol does not write
        raise Refused("suspension", "This reason or this time cannot be kept.") from error


def from_form(fields: Mapping[str, str], language: str) -> Suspension:
    """The suspension a form of the pages asks for: `reason`, the day and time of `when` (`at` in UTC when the script
    wrote it, else in the zone of the server) and `messages`."""
    until = None
    typed, sent = fields.get("when", "").strip(), fields.get("at", "")
    if typed or sent:
        found = parse_time(sent)
        if found is None:
            try:
                found = None if sent == "gap" else datetime.strptime(typed, "%Y-%m-%dT%H:%M").astimezone()
            except ValueError:
                found = None
        if found is None:
            raise Refused("suspension", "Choose a day and a time.")
        until = utc(found)
    return built(fields.get("reason", ""), until, bool(fields.get("messages")), language)


def as_form(kept: Suspension | None) -> dict[str, object]:
    """What the fields of the form hold: the suspension there is, or a new one with its messages open."""
    until = parse_time(kept.until) if kept is not None else None
    return {
        "reason": (kept.reason or "") if kept is not None else "",
        "at": kept.until or "" if kept is not None else "",
        "when": until.astimezone().strftime("%Y-%m-%dT%H:%M") if until is not None else "",
        "messages": kept.messages if kept is not None else True,
    }
