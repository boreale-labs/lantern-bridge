# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The documents of the accounts, their consoles, their game requests and their messages (api/people.py), and what a
request may ask of them. A field without a value is left out."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from lantern_bridge.api.answers import Listed
from lantern_bridge.api.routes import Asked, Document

Name = Annotated[str, Field(max_length=64)]
#: The most accounts or consoles one request may name, the most accounts it may invite, and the most games it answers.
MOST, MOST_INVITED, MOST_ANSWERED = 500, 200, 1000


class AgeLimit(BaseModel):
    """An age limit, as Lantern writes it. A console paired by another tool may have one of a rating system."""

    model_config = ConfigDict(extra="forbid")
    age: int | None = Field(default=None, ge=0, le=99)
    system: str | None = None
    rating: str | None = None
    unrated: str | None = Field(default=None, description="`hide`: what has no rating is not shown either.")


class AskedLimit(Asked):
    age: int = Field(ge=1, le=99)
    unrated: Literal["show", "hide"] | None = None


# -- the accounts --------------------------------------------------------------------------------------


class Suspension(BaseModel):
    """Why an access is suspended (spec § 5.11)."""

    reason: str | None = Field(default=None, description="What the one suspended reads.")
    language: str | None = None
    until: str | None = Field(default=None, description="When it ends by itself; absent: when somebody lifts it.")
    messages: bool = Field(default=True, description="Whether their messages stay open meanwhile.")


class AskedSuspension(Asked):
    """What to say of a suspension. What is absent is not said: it replaces what there was."""

    reason: Annotated[str, Field(max_length=512)] | None = Field(
        default=None, description="Plain text the one suspended reads, 512 bytes of UTF-8 at most."
    )
    language: Annotated[str, Field(max_length=35)] | None = Field(default=None, description="The language of it: `en`.")
    until: str | None = Field(default=None, description="A time to come, as `2027-01-07T00:00:00Z`.")
    messages: bool = True


class Account(BaseModel):
    name: str
    state: Literal["active", "frozen"]
    suspension: Suspension | None = Field(default=None, description="With `state` `frozen`, what was said of it.")
    scopes: list[str] = Field(description="What it may do, as the Lantern protocol names it.")
    rating_cap: AgeLimit | None = Field(default=None, description="Its age limit, on all its consoles.")
    devices: int = Field(description="How many consoles it has.")
    looked_after_by: list[str] = Field(description="The accounts that look after this one, from their pages.")
    created: str
    last_used: str | None = Field(default=None, description="When one of its consoles last came.")
    protected: bool = Field(description="It holds a right only an administrator may give: no token changes it.")


class Accounts(Listed):
    items: list[Account]


class AccountSheet(Document, Account):
    """An account."""


class NewAccount(Asked):
    """An account to create: with a `preset`, or with its `scopes`."""

    name: Name = Field(description="Letters, digits, `-`, `_` and `.`; no other account has it, whatever its capitals.")
    preset: Literal["full", "child", "guest"] | None = Field(
        default=None, description="Ready-made rights. `child`: with an age limit, of 12 unless `rating_cap` says it."
    )
    scopes: list[str] | None = Field(default=None, max_length=20)
    rating_cap: AskedLimit | None = None
    state: Literal["active", "frozen"] = "active"


class AccountChange(Asked):
    """What to change of an account; what is absent stays."""

    state: Literal["active", "frozen"] | None = None
    suspension: AskedSuspension | None = Field(default=None, description="Only with `state` `frozen`.")
    scopes: list[str] | None = Field(
        default=None, max_length=20, description="All it may do from now on: its consoles lose what it loses."
    )
    rating_cap: AskedLimit | None = Field(default=None, description="Its age limit; `null` takes it away.")


class AccountGone(Document):
    """An account that was deleted."""

    name: str
    deleted: Literal[True] = True


class AccountGroup(Asked):
    """One gesture on several accounts."""

    do: Literal["freeze", "thaw", "scopes"]
    accounts: list[Name] = Field(min_length=1, max_length=MOST)
    add: list[str] = Field(default=[], max_length=20, description="With `scopes`: the rights they get.")
    remove: list[str] = Field(default=[], max_length=20, description="With `scopes`: the rights they lose.")
    dry_run: bool = False


Result = Annotated[
    Literal["changed", "unchanged", "not_found", "protected", "refused"],
    Field(
        description="`protected`: only an administrator may change it, on the pages. `refused`: nothing would be left "
        "of its rights."
    ),
]


class GroupLine(BaseModel):
    id: str = Field(description="The name of the account, or the id of the console.")
    result: Result


class Grouped(Document):
    """What a gesture did, line by line."""

    items: list[GroupLine]
    changed: int
    dry_run: bool


# -- the consoles --------------------------------------------------------------------------------------


class App(BaseModel):
    name: str
    version: str


class Device(BaseModel):
    id: str
    name: str
    account: str
    state: Literal["active", "suspended"]
    suspension: Suspension | None = Field(default=None, description="With `state` `suspended`, what was said of it.")
    held: bool = Field(
        default=False,
        description="Whether it is held: it no longer shares what this server requires, and its app is refused "
        "until its user agrees again. Nothing is erased, and its pairing stays.",
    )
    scopes: list[str] = Field(description="What it may do, never more than its account.")
    rating_cap: AgeLimit | None = Field(default=None, description="Its own age limit: the stricter of the two holds.")
    app: App | None = Field(default=None, description="The app it was paired with, as it says it.")
    created: str = Field(description="When it was paired.")
    last_used: str | None = None
    expires: str | None = None
    invitation: str | None = Field(default=None, description="The id of the invitation it came by.")


class Devices(Listed):
    items: list[Device]


class DeviceSheet(Document, Device):
    """A console."""


class DeviceChange(Asked):
    """What to change of a console; what is absent stays."""

    name: Annotated[str, Field(max_length=200)] | None = None
    state: Literal["active", "suspended"] | None = None
    suspension: AskedSuspension | None = Field(default=None, description="Only with `state` `suspended`.")
    scopes: list[str] | None = Field(
        default=None, max_length=20, description="The rights it keeps. It gets none back: that takes a new pairing."
    )
    rating_cap: AskedLimit | None = Field(default=None, description="Its own age limit; `null` takes it away.")


class DeviceGone(Document):
    """A console that was signed out."""

    id: str
    revoked: Literal[True] = True


class DeviceGroup(Asked):
    """One gesture on several consoles."""

    do: Literal["suspend", "resume", "revoke", "scopes"]
    devices: list[Name] = Field(min_length=1, max_length=MOST)
    remove: list[str] = Field(default=[], max_length=20, description="With `scopes`: the rights they lose.")
    dry_run: bool = False


# -- the ways in ---------------------------------------------------------------------------------------


class Pairing(BaseModel):
    id: str
    device: str = Field(description="The name the console gives itself.")
    scopes: list[str] = Field(description="What it asks for.")
    key: str | None = Field(default=None, description="The short fingerprint of its key.")
    app: App | None = None
    created: str
    expires: str
    state: Literal["waiting", "seen"] = Field(
        default="waiting", description="`seen` once somebody typed its code on a page of this server: it says so."
    )
    left: int = Field(default=0, description="The seconds left to its code.")
    agreed: list[str] = Field(
        default_factory=list, description="What this server requires that its user agreed to share, on the console."
    )
    agreed_services: list[str] = Field(
        default_factory=list,
        description="The services this server requires that its user agreed to use: `app_backups`, `saves`.",
    )


class Pairings(Listed):
    """The consoles that wait to be let in. Their codes are on their screens only."""

    items: list[Pairing]


class Approval(Asked):
    """The account that lets a console in."""

    account: Name
    code: str = Field(max_length=32, description="The code the console shows: it says this is the right console.")
    scopes: list[str] | None = Field(default=None, max_length=20, description="Absent: what it asks for.")
    rating_cap: AskedLimit | None = Field(default=None, description="An age limit of its own.")


class Paired(Document):
    """A console that was let in: it takes its token itself."""

    id: str
    account: str
    scopes: list[str] = Field(description="What it got: what it asked for and its account has.")


class Refused(Document):
    """A console that was refused."""

    id: str
    refused: Literal[True] = True


class Invitation(BaseModel):
    id: str
    account: str
    scopes: list[str]
    devices: int = Field(description="How many consoles it lets in.")
    used: int = Field(description="How many came.")
    created: str
    expires: str
    note: str | None = None


class Invitations(Listed):
    """The invitations that still work. Their codes were given once, when they were made."""

    items: list[Invitation]


class NewInvitations(Asked):
    """An invitation for each of these accounts."""

    accounts: list[Name] = Field(min_length=1, max_length=MOST_INVITED)
    devices: int = Field(default=1, ge=1, le=20, description="How many consoles each lets in.")
    days: int = Field(default=7, ge=1, le=30)
    note: str = Field(default="", max_length=120)
    dry_run: bool = False


class InvitationLine(BaseModel):
    account: str
    result: Literal["made", "not_found", "protected", "full"] = Field(
        description="`protected`: only an administrator may invite for it. `full`: there are 1 000 already."
    )
    id: str | None = None
    code: str | None = Field(default=None, description="What is typed on the console: a secret, given this once.")
    link: str | None = Field(default=None, description="The page that shows it; absent without an address to give.")
    expires: str | None = None


class Invited(Document):
    """The invitations made, line by line."""

    items: list[InvitationLine]
    dry_run: bool


class InvitationGone(Document):
    """An invitation that lets nobody in any more."""

    id: str
    revoked: Literal[True] = True


# -- the games they ask for ----------------------------------------------------------------------------


class GameRequest(BaseModel):
    id: str
    account: str | None = Field(default=None, description="Who asks. Not for a member, who sees their own.")
    platform: str
    title_id: str
    name: str | None = None
    status: Literal["open", "done", "declined"]
    created: str
    updated: str | None = Field(default=None, description="When it was answered.")
    reason: str | None = Field(default=None, description="What was said with a refusal.")


class GameRequests(Listed):
    items: list[GameRequest]


class GameRequestSheet(Document, GameRequest):
    """A game somebody asks for."""


class NewRequest(Asked):
    """A game a member asks for."""

    title_id: str = Field(max_length=64)
    platform: str = Field(default="switch", max_length=32)


class RequestGone(Document):
    """A request that was withdrawn."""

    id: str
    withdrawn: Literal[True] = True


class Answers(Asked):
    """The same answer to several requests."""

    requests: list[Name] = Field(min_length=1, max_length=MOST_ANSWERED)
    answer: Literal["done", "declined"] = Field(description="`done`: the game was added.")
    reason: str = Field(default="", max_length=512, description="A word with `declined`, 512 bytes at most.")
    dry_run: bool = False


class AnswerLine(BaseModel):
    id: str
    result: Literal["answered", "not_open", "not_found"] = Field(
        description="`not_open`: it has its answer already, which is final."
    )


class Answered(Document):
    """What became of each request."""

    items: list[AnswerLine]
    dry_run: bool


# -- the messages --------------------------------------------------------------------------------------


class Message(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    id: str
    sender: Literal["account", "server"] = Field(alias="from", description="`server`: whoever runs the bridge.")
    account: str | None = Field(default=None, description="Whose conversation it is in; absent for an announcement.")
    announcement: bool = Field(description="It was sent to everybody.")
    created: str
    body: str
    device: str | None = Field(default=None, description="The console it was written on.")
    level: str | None = None
    author: str | None = None
    language: str | None = None
    reply_to: str | None = None
    expires: str | None = None


class Messages(Listed):
    items: list[Message]


class MessageSheet(Document, Message):
    """A message."""


class NewMessage(Asked):
    """A plain text for an `account`, or for `everyone`."""

    client_id: str = Field(
        pattern="^[A-Za-z0-9_-]{16,64}$", description="Drawn for this message: sent again, it is the same message."
    )
    account: Name | None = None
    everyone: Literal[True] | None = None
    body: str = Field(max_length=4096)
    level: str = Field(default="info", max_length=32, description="`info`, or another the server offers.")
    author: str | None = Field(default=None, max_length=512, description="The name to sign with.")
    language: str | None = Field(default=None, max_length=35)
    reply_to: str | None = Field(default=None, max_length=64)
    expires: str | None = Field(default=None, max_length=40, description="When it goes away by itself.")


class Receipt(BaseModel):
    account: str
    view: Literal["seen", "not_seen", "unknown"] = Field(
        description="`unknown`: this person does not say what they saw, or did not when it was sent."
    )
    seen: str | None = None
    answer: str | None = Field(default=None, description="The choice they made, in words, when the message asks.")
    answered: str | None = None


class Receipts(Listed):
    """Whom a message was sent to, and what came back."""

    items: list[Receipt]


class Last(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    id: str
    sender: Literal["account", "server"] = Field(alias="from")
    created: str


class Conversation(BaseModel):
    account: str
    waiting: bool = Field(description="Its last message is the person's, and nobody answered nor settled it.")
    messages: int
    last: Last


class Conversations(Listed):
    items: list[Conversation]


class Settle(Asked):
    """Up to which message there is nothing to answer."""

    up_to: str = Field(max_length=64, description="The last message that was read: one that came since still waits.")


class Settled(Document):
    """A conversation, once settled."""

    account: str
    waiting: bool
