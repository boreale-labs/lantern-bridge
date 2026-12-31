# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The tokens of the API as the pages show them: what each right opens, in words, and what a form asks for.

The page of the operators (the API, in the settings) and the one of a person (*Security*, in ``/account``) both read
this. The tokens themselves are in ``api/tokens.py``; nothing here ever holds the secret of one.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass

from lantern.server.accounts import User

from lantern_bridge.admin.listing import Column, Listing, arrange
from lantern_bridge.api.rights import (
    ACCOUNTS,
    CLOSED,
    MEMBER_RIGHTS,
    MEMBER_ROUTED,
    OF_EVENTS,
    RIGHTS,
    ROUTED,
    SOURCES,
    TEMPLATES,
    for_member,
)
from lantern_bridge.api.tokens import DEFAULT_DAYS, Token
from lantern_bridge.history import Event

#: A token that ends within this long is said to end soon, on its line and on the home page.
SOON = 7 * 86400.0


@dataclass(frozen=True, slots=True)
class Right:
    """A right in words (English, translated by the page). `risk`: what a token that leaks could do with it; making
    one that has it is asked twice."""

    label: str
    what: str
    risk: str = ""


WORDS: dict[str, Right] = {
    "status.read": Right("See how the bridge is", "Its health, its sources, its tasks, its backups, a newer version."),
    "sources.scan": Right("Read the sources again", "Try a source, look for homebrew releases."),
    "sources.hash": Right("Check the files again", "Every file of a source, or those chosen."),
    "mirrors.run": Right("Run the mirrors", "Pause one, resume it, or have it take its copies again."),
    "maintenance.write": Right(
        "Put the bridge in maintenance",
        "Plan a maintenance, change it or end it.",
        "It can make every console wait.",
    ),
    "journal.read": Right("Read the journal", "What happened and who did it, sign-ins and tokens included."),
    "statistics.read": Right("Read the statistics", "Totals of the consoles that share them, without any name."),
    "library.read": Right("Read the library", "The games, updates and add-ons, and what comes or goes."),
    "library.match": Right("Say which game a file is", "For a file the library leaves aside."),
    "library.convert": Right("Convert game files", "Compress or decompress them, and stop a conversion."),
    "library.pin": Right("Pin games", "A pinned game always stays on the bridge."),
    "homebrew.write": Right("Follow homebrew", "Which repositories and homebrew are offered to the consoles."),
    "sheets.write": Right(
        "Change the sheets of games",
        "Write their texts, put their images, raise their age rating.",
        "It can change what everyone reads of a game.",
    ),
    "sheets.age": Right(
        "Open games to younger people",
        "Lower or remove an age rating, together with the right to change the sheets.",
        "It can lift what keeps a game from a child.",
    ),
    "files.delete": Right(
        "Delete game files", "Files are erased from the disk.", "It can erase game files from the disk, for good."
    ),
    "inbox.read": Right(
        "See the arrival folder", "What waits in it, what was filed or set aside and why, with the names of the files."
    ),
    "inbox.undo": Right(
        "Undo a filing", "Take a filed file out of the library again, into the folder of what is set aside."
    ),
    "people.read": Right("See the accounts and the consoles", "Their names and rights, the pairings, the invitations."),
    "accounts.write": Right(
        "Manage the accounts",
        "Create or freeze an account, change its rights and its age limit.",
        "It can shut people out, and give them more.",
    ),
    "people.delete": Right(
        "Delete accounts",
        "An account goes with its saves, its messages and its consoles.",
        "It can delete accounts and all their saves, for good.",
    ),
    "devices.write": Right(
        "Manage the consoles",
        "Rename or suspend a console, narrow its rights, change its age limit, sign it out.",
        "It can shut consoles out, and change their age limit.",
    ),
    "pairings.approve": Right("Let consoles in", "Approve or refuse a console that waits.", "It can let consoles in."),
    "invitations.write": Right("Invite consoles", "Make an invitation, or end one.", "It can let consoles in."),
    "queue.write": Right("Arrange the waiting line", "Move a console, give it a fast pass, take its place away."),
    "requests.read": Right("See the game requests", "Which games are asked for, by whom, and your answers."),
    "requests.answer": Right("Answer the game requests", "Say that a game was added, or decline it."),
    "messages.read": Right(
        "Read the messages", "What people and you write to each other.", "It can read the private messages of everyone."
    ),
    "messages.send": Right(
        "Send messages", "To one account or to all of them.", "It can write to everyone in your name."
    ),
    "settings.read": Right("Read the settings", "Without those of the access, and never a password."),
    "settings.write": Right("Change the settings", "The same ones.", "It can change how the bridge works."),
    "backup.run": Right("Make a backup", "On the machine of the bridge. It cannot be downloaded."),
    "webhooks.run": Right("Run the webhooks", "Test one, send a call again, pause or resume it."),
}
#: The rights in the order and the groups of the form.
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Bridge",
        (
            "status.read",
            "sources.scan",
            "sources.hash",
            "mirrors.run",
            "maintenance.write",
            "journal.read",
            "statistics.read",
        ),
    ),
    (
        "Library",
        (
            "library.read",
            "library.match",
            "library.convert",
            "library.pin",
            "homebrew.write",
            "sheets.write",
            "sheets.age",
            "files.delete",
            "inbox.read",
            "inbox.undo",
        ),
    ),
    (
        "People",
        (
            "people.read",
            "accounts.write",
            "people.delete",
            "devices.write",
            "pairings.approve",
            "invitations.write",
            "queue.write",
        ),
    ),
    ("Requests and messages", ("requests.read", "requests.answer", "messages.read", "messages.send")),
    ("Settings", ("settings.read", "settings.write", "backup.run", "webhooks.run")),
)
#: The same rights for a person, whose token stays within their own account.
OWN: dict[str, Right] = {
    "library.read": Right("Read the library", "The games this account sees, and no other."),
    "requests.read": Right("See the game requests of this account", "Its own only, with the answers."),
    "requests.ask": Right("Ask for games", "In the name of this account."),
}
#: The ready-made choices, then the one by hand.
KINDS: tuple[tuple[str, str, str], ...] = (
    ("read", "Read only", "How the bridge is, its library and the game requests. It changes nothing."),
    ("automation", "Automation", "The same, and it may read the sources again."),
    ("custom", "Custom", "You tick each right yourself."),
)
ENDLESS = "It never ends: if it leaks, it works until you revoke it."


def serves(right: str, *, own: bool = False) -> str:
    """What to say of a right the API does not use yet, or only for its events; empty when a route asks for it."""
    if right in (MEMBER_ROUTED if own else ROUTED):
        return ""
    return "Only for the events, for now." if right in OF_EVENTS and not own else "Nothing uses it yet."


@dataclass(frozen=True, slots=True)
class Draft:
    """The token a form asks for."""

    name: str = ""
    kind: str = "read"
    rights: tuple[str, ...] = ()
    days: int | None = DEFAULT_DAYS
    networks: str = ""  # as typed; the store says what is wrong in it
    sources: tuple[str, ...] = ()  # none ticked: every source
    accounts: tuple[str, ...] = ()  # likewise

    @property
    def risks(self) -> list[tuple[str, str]]:
        """What has to be said before it is made: a key, and the sentence."""
        found = [(right, WORDS[right].risk) for right in self.rights if WORDS[right].risk]
        return [*found, ("endless", ENDLESS)] if self.days is None else found

    @property
    def seal(self) -> str:
        """What the second answer agrees to: another choice made in the meantime is asked again."""
        return " ".join(key for key, _ in self.risks)


def read(f: Mapping[str, str], *, own: bool = False) -> Draft:
    """The form, as it is: the store says what is wrong in it."""
    kind = f.get("kind", "read") if not own else "custom"
    ticked = tuple(right for right in RIGHTS if f"right.{right}" in f)
    days = f.get("days", str(DEFAULT_DAYS))
    return Draft(
        name=" ".join(f.get("name", "").split()),
        kind=kind,
        rights=TEMPLATES.get(kind, ticked),
        days=None if days == "never" else int(days) if days.isascii() and days.isdigit() and len(days) < 6 else 0,
        networks=" ".join(f.get("from", "").split()),
        sources=ticked_in(f, "source"),
        accounts=ticked_in(f, "account"),
    )


def ticked_in(f: Mapping[str, str], kind: str) -> tuple[str, ...]:
    """The boxes of one list that a form has ticked: `source.<id>`, `account.<name>`."""
    mark = f"{kind}."
    return tuple(sorted(key.removeprefix(mark) for key in f if key.startswith(mark)))


def closed(rights: Collection[str], sources: Collection[object], accounts: Collection[object]) -> tuple[str, ...]:
    """Those of these rights that open nothing to a token with these limits."""
    limits = ((SOURCES, sources), (ACCOUNTS, accounts))
    return tuple(r for r in rights if any(limit and r in CLOSED[kind] for kind, limit in limits))


def about(token: Token, events: Collection[Event]) -> list[Event]:
    """The lines of the journal about this token: what it did or was refused, and what was done to it, since it was
    made (a name may be taken again)."""
    actor, since = f"API: {token.name}", token.created - 1
    return [
        e
        for e in events
        if e.ts >= since
        and (
            e.actor == actor or (e.kind.startswith("token_") and e.subject == token.name and e.detail == token.account)
        )
    ]


def on(stamp: float) -> str:
    """The day a token was used or ends, which is kept as a day of UTC."""
    return time.strftime("%Y-%m-%d", time.gmtime(stamp))


def soon(token: Token, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    return token.expires is not None and now < token.expires <= now + SOON


def standing(token: Token, user: User | None, member_rights: Collection[str]) -> tuple[str, tuple[str, ...]]:
    """What a token may do now, and in a word why nothing (empty when it works); the door of the API decides alike."""
    if token.expired():
        return "ended", token.rights
    if not token.member:
        return "", token.rights
    if user is None or user.created != token.account_created:
        return "account deleted", token.rights
    if user.state != "active":
        return "account frozen", token.rights
    most = for_member(user.scopes, member_rights)
    left = tuple(right for right in token.rights if right in most)
    return ("" if left else "no right left"), left or token.rights


def listed(tokens: Collection[Token], asked: Mapping[str, str], path: str, t: Callable[..., str]) -> Listing[Token]:
    """The list of the operators: the bridge's own first, then those of the accounts."""
    now = time.time()
    return arrange(
        sorted(tokens, key=lambda token: (token.account.casefold(), token.name.casefold())),
        asked,
        path,
        {
            "name": Column(t("Name"), lambda token: token.name),
            "used": Column(t("Last used"), lambda token: token.used, down=True),
            "ends": Column(t("Ends"), lambda token: token.expires),
        },
        default="name",
        text=lambda token: " ".join((token.name, token.account, token.made_by)),
        kinds=(
            ("bridge", t("Of the bridge"), lambda token: not token.member),
            ("accounts", t("Of the accounts"), lambda token: token.member),
            ("ending", t("Ended or ending soon"), lambda token: token.expired(now) or soon(token, now)),
        ),
        anchor="tokens",
    )


def member_choices(scopes: Collection[str], member_rights: Collection[str]) -> tuple[str, ...]:
    """The rights a person may give to a token of their own."""
    return tuple(right for right in MEMBER_RIGHTS if right in for_member(scopes, member_rights))
