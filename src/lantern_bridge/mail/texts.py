# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the messages say, and how they look.

A kind of message is one entry of `KINDS`: its texts are those of the catalogs, so a message speaks the language of its
person. It is written when it leaves, once as a page and once as text; the page says everything without its picture,
follows the light or dark of the mailbox, asks nothing of the network, and its links are the bridge's own, as they are:
nothing tells who read it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from importlib import resources

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape

from lantern_bridge.mail.ways import Mail

Translate = Callable[..., str]

#: The names of what a message may carry, as it shows them (`facts`), in this order.
FACTS = {
    "browser": "Browser",
    "device": "Name",
    "when": "When",
    "server_address": "Address of the server",
    "code": "Code",
    "until": "Valid until",
}


@dataclass(frozen=True, slots=True)
class Kind:
    subject: str
    line: str
    button: str = ""
    path: str = ""  # of the bridge, where the button leads; the code of the message goes after a `#`, which no log sees
    after: str = ""
    label: str = ""  # how the operators' list calls it, when its subject does not say it
    footer: str = "This message comes from {server}, for the account {account}."


_NOT_YOU = "If it was not you, change your password and tell the person who runs the server."
_ABOUT = "This is about the account {account} on {server}."
_STRANGER = "This message comes from {server}. You get it because somebody typed this address there."

KINDS = {
    "check": Kind(
        "Confirm your address",
        "The account {account} on {server} asks to use this address. Confirm it to get the messages about it.",
        "Confirm this address",
        "/account/email",
        "The link serves once, for 24 hours. If you did not ask for this, do nothing: this address will not be used.",
        footer=_STRANGER,
    ),
    "reset": Kind(
        "Choose a new password",
        "Somebody asked for a new password for the account {account} on {server}.",
        "Choose a new password",
        "/account/reset",
        "The link serves once, for 30 minutes. If it was not you, do nothing: your password stays as it is.",
    ),
    "password": Kind(
        "Your password was changed",
        _ABOUT + " Every other session has ended.",
        "Choose a new password",
        "/account/forgot",
        "If it was not you, choose a new password now and tell the person who runs the server.",
    ),
    "signin": Kind(
        "New sign-in to your account",
        "Somebody signed in to the account {account} on {server} from a browser it did not know.",
        "Open my account",
        "/account/security",
        _NOT_YOU,
    ),
    "address": Kind(
        "This address is no longer used",
        "The messages about the account {account} on {server} no longer come here.",
        "Open my account",
        "/account/security",
        _NOT_YOU,
    ),
    "second_on": Kind("Two-factor sign-in turned on", _ABOUT, "Open my account", "/account/security", _NOT_YOU),
    "second_off": Kind("Two-factor sign-in turned off", _ABOUT, "Open my account", "/account/security", _NOT_YOU),
    "second_reset": Kind("Two-factor sign-in reset", _ABOUT, "Open my account", "/account/security", _NOT_YOU),
    "passkey_added": Kind("A passkey was added", _ABOUT, "Open my account", "/account/security", _NOT_YOU),
    "passkey_removed": Kind("A passkey was removed", _ABOUT, "Open my account", "/account/security", _NOT_YOU),
    "closed": Kind(
        "Your account is closed",
        "The account {account} on {server} was deleted, with everything this server kept about it.",
        after="This address is erased too: this is the last message you get.",
    ),
    "first": Kind(
        "Your account is ready",
        "The person who runs {server} opened its pages to you, for the account {account}. Choose how you will sign in.",
        "Open my account",
        "/account/first",
        "The link serves once, for {days} days. Using it also keeps this address for the messages about your account; "
        "you can remove it there.",
        footer=_STRANGER,
    ),
    "console": Kind(
        "You are invited to {server}",
        "Add this server in a Lantern-compatible app on your console, then type the code.",
        "Open the invitation",
        "/pair?",
        "The code serves once. If you do not know this server, do nothing.",
        label="Invitation",
        footer=_STRANGER,
    ),
    "test": Kind(
        "The e-mails of {server} work",
        "This is the test message you asked for. The bridge can write to the people who use it.",
        after="Look at where it arrived: if it is among the spam, check the domain on the page of the settings.",
        label="Test message",
        footer=_STRANGER,
    ),
}


def label(kind: str) -> str:
    """What the operators' list calls a message."""
    found = KINDS.get(kind)
    return (found.label or found.subject) if found is not None else kind


@cache
def _env() -> Environment:
    return Environment(
        loader=PackageLoader("lantern_bridge.mail", "templates"),
        autoescape=select_autoescape(["html"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )


@cache
def pictures() -> Mapping[str, bytes]:
    folder = resources.files("lantern_bridge.mail") / "pictures"
    return {name: (folder / f"{name}.png").read_bytes() for name in ("day", "night")}


def moment(at: float) -> str:
    """A date everybody reads the same way, with the clock it is told by."""
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M UTC")


def write(
    ident: str,
    to: str,
    kind: str,
    *,
    server: str,
    site: str,
    account: str,
    lang: str,
    tr: Translate,
    code: str = "",
    facts: Mapping[str, str] | None = None,
) -> Mail:
    """The whole message. The same words come out of the same facts: one that is sent again is the same."""
    what, facts = KINDS[kind], facts or {}
    said = {"server": server, "account": account, "days": facts.get("days", "")}

    def text(key: str) -> str:
        return tr(key, **said) if key else ""

    mark = "#" if code and not what.path.endswith("?") else ""
    link = f"{site}{what.path}{mark}{code}" if what.path else ""
    title = " ".join(text(what.subject).split())
    shown = {
        "lang": lang,
        "server": server,
        "title": title,
        "line": text(what.line),
        "facts": [(tr(name), facts[key]) for key, name in FACTS.items() if facts.get(key)],
        "button": text(what.button),
        "link": link,
        "after": text(what.after),
        "footer": text(what.footer),
        "or_link": tr("If the button does nothing, copy this address into your browser:"),
    }
    env = _env()
    return Mail(
        id=ident,
        to=to,
        subject=title,
        text=env.get_template("letter.txt").render(shown),
        html=env.get_template("letter.html").render(shown),
        images=pictures(),
    )
