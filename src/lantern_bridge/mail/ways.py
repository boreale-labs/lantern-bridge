# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How a message leaves: through Resend's API, or through any server that speaks SMTP.

A way takes one message and answers what became of it. It never raises for what a network or a service does, and it
never says an address, a key or a word of the message: its answer is a word (`WHY`) that a page puts in its reader's
language. To add a service: a class with `send`, its name in `config.MAIL_WAYS`, its case in `way_of`.
"""

from __future__ import annotations

import re
import smtplib
import ssl
from base64 import b64encode
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP as SMTP_POLICY
from email.utils import format_datetime
from typing import Protocol

import httpx

from lantern_bridge import __version__
from lantern_bridge.config import MailPlan

TIMEOUT = 15.0
RESEND = "https://api.resend.com"
#: The mark on a message at Resend, which its events give back: the id of the message (returns.py).
TAG = "lantern_bridge"
#: Seconds everything waits when the service refuses the bridge itself: a wrong key is not right a minute later.
HOLD = 1800.0

#: What an answer says: taken; not now, try this one again; this one never; nothing can leave for now; and it is not
#: known whether it left (the connection broke at the very end), so it does not go twice.
SENT, AGAIN, NEVER, STOP, UNSURE = "sent", "again", "never", "stop", "unsure"

#: Why, for the pages.
WHY = {
    "network": "The service does not answer.",
    "service": "The service has a trouble of its own.",
    "rate": "The service asks to slow down.",
    "quota_day": "The day's allowance of the service is used up: it starts again at midnight UTC.",
    "quota_month": "The month's allowance of the service is used up.",
    "key": "The service refuses the key.",
    "login": "The server refuses the user or the password.",
    "sender": "The service refuses the sender's address: its domain may not be verified there yet.",
    "tls": "The server's certificate is not accepted, or it offers no encryption.",
    "secret": "The key or the password is missing: write it again.",
    "sealed": "The bridge can no longer read this message: its seal.key changed.",
    "refused": "The recipient's address was refused.",
    "back": "It came back: this address does not exist, or takes no mail any more.",
    "later": "It came back: the mailbox was full, or did not want this message.",
    "suppressed": "Resend no longer writes to this address: it is on its suppression list.",
    "complaint": "Its reader called it spam.",
    "content": "The service refuses this message.",
    "unsure": "The connection broke at the last moment: it may have left, so it is not sent twice.",
    "late": "It could not leave in time.",
    "restored": "The bridge was put back from a backup: it may have left already.",
    "tries": "Every try failed.",
}


@dataclass(frozen=True, slots=True)
class Mail:
    """A message ready to leave."""

    id: str
    to: str = field(repr=False)
    subject: str = field(repr=False)
    text: str = field(repr=False)
    html: str = field(repr=False)
    images: Mapping[str, bytes] = field(default_factory=dict, repr=False)  # what the page shows, by `cid:` name
    #: The address that stops the messages of this kind, for those a person chose to get (RFC 8058).
    stop: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class Answer:
    what: str
    why: str = ""
    after: float | None = None  # seconds the service asks to wait
    gone: bool = False  # the server says that the address itself takes no mail: nothing more is to go there


class Way(Protocol):
    def send(self, mail: Mail) -> Answer: ...

    def close(self) -> None: ...


#: What tells a mailbox that a machine wrote: no "I am on holiday" comes back (RFC 3834).
_AUTOMATIC = {"Auto-Submitted": "auto-generated", "X-Auto-Response-Suppress": "All"}


def _stopping(mail: Mail) -> dict[str, str]:
    """What a mailbox shows its own "Unsubscribe" with: it then posts to that address by itself."""
    if not mail.stop:
        return {}
    return {"List-Unsubscribe": f"<{mail.stop}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


#: What a server says of the address: it does not exist, moved, or is closed (RFC 3463, 5.1.x and 5.2.1). 5.7.x is about
#: who sends, 5.2.2 a full mailbox, 5.1.7 and 5.1.8 the sender's address: none of them says anything of this one.
_GONE = re.compile(rb"\s*5\.(?:1\.(?:0|1|2|3|6|10)|2\.1)\b")
_CODED = re.compile(rb"\s*5\.\d{1,3}\.\d{1,3}\b")


def _gone(code: int, said: bytes, *, bare: bool) -> bool:
    """Whether a refusal is about the address for good. A server that gives no detailed code is believed on the number
    alone when it answered the address (`bare`), unless it speaks of relaying: it is the bridge it does not want."""
    if _CODED.match(said) and not said.lstrip().startswith(b"5.0.0"):
        return _GONE.match(said) is not None
    return bare and code in (550, 551, 553) and b"relay" not in said.lower()


def picture_kind(data: bytes) -> str:
    """`png` or `jpeg`, the two a message may hold."""
    return "jpeg" if data.startswith(b"\xff\xd8\xff") else "png"


def _seconds(value: str | None) -> float | None:
    said = (value or "").strip()
    return min(float(said), 86400.0) if said.isascii() and said.isdigit() and len(said) < 9 else None


def _to_midnight(now: datetime) -> float:
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    return (midnight - now).total_seconds()


class Resend:
    """https://resend.com/docs/api-reference/emails/send-email. The id of the message is its `Idempotency-Key`: one
    that is sent again within a day, because its answer was lost, leaves once."""

    def __init__(self, plan: MailPlan, name: str, key: str, base: str = RESEND) -> None:
        self.plan, self.name = plan, name
        self._client = httpx.Client(
            base_url=base,
            timeout=TIMEOUT,
            headers={"Authorization": f"Bearer {key}", "User-Agent": f"lantern-bridge/{__version__}"},
        )

    def send(self, mail: Mail) -> Answer:
        body = {
            "from": str(Address(self.name, addr_spec=self.plan.sender)),
            "to": [mail.to],
            "subject": mail.subject,
            "html": mail.html,
            "text": mail.text,
            "headers": _AUTOMATIC | _stopping(mail),
            "tags": [{"name": TAG, "value": mail.id}],
            "attachments": [
                {
                    "filename": f"{cid}.{(kind := picture_kind(data))}",
                    "content": b64encode(data).decode(),
                    "content_type": f"image/{kind}",
                    "content_id": cid,
                }
                for cid, data in mail.images.items()
            ],
        }
        if self.plan.reply_to:
            body["reply_to"] = self.plan.reply_to
        try:
            reply = self._client.post("/emails", json=body, headers={"Idempotency-Key": mail.id})
        except httpx.HTTPError:
            return Answer(AGAIN, "network")
        if reply.is_success:
            return Answer(SENT)
        try:
            said = reply.json()
        except ValueError:
            said = None
        said = said if isinstance(said, dict) else {}
        return self._refused(reply, str(said.get("name", "")), str(said.get("message", "")).lower())

    @staticmethod
    def _refused(reply: httpx.Response, name: str, message: str) -> Answer:
        after = _seconds(reply.headers.get("retry-after"))
        if name == "daily_quota_exceeded":
            return Answer(STOP, "quota_day", _to_midnight(datetime.now(UTC)))
        if name == "monthly_quota_exceeded":
            return Answer(STOP, "quota_month", 6 * 3600.0)
        if reply.status_code == 429:
            return Answer(STOP, "rate", max(after or 0.0, 2.0))
        if reply.status_code >= 500 or name in ("concurrent_idempotent_requests", "resource_locked"):
            return Answer(AGAIN, "service", after)
        if reply.status_code == 409:  # the same id was taken with other words: it left already
            return Answer(UNSURE, "unsure")
        if name in ("missing_api_key", "restricted_api_key", "suspended_api_key", "invalid_permission"):
            return Answer(STOP, "key", HOLD)
        if reply.status_code == 401 or "api key" in message:
            return Answer(STOP, "key", HOLD)
        if reply.status_code == 403:  # a domain that is not verified, or the address for trying alone
            return Answer(STOP, "sender", HOLD)
        return Answer(NEVER, "refused" if "`to`" in message else "content")

    def close(self) -> None:
        self._client.close()


class Smtp:
    """One connection a message: they are few, and a server closes the one that waits."""

    def __init__(self, plan: MailPlan, name: str, password: str | None, tls: ssl.SSLContext | None = None) -> None:
        self.plan, self.name, self.password = plan, name, password
        self.tls = tls or ssl.create_default_context()

    def message(self, mail: Mail) -> EmailMessage:
        out = EmailMessage(policy=SMTP_POLICY.clone(cte_type="7bit"))
        out["From"] = Address(self.name, addr_spec=self.plan.sender)
        out["To"] = Address(addr_spec=mail.to)
        out["Subject"] = mail.subject
        out["Date"] = format_datetime(datetime.now(UTC))
        out["Message-ID"] = f"<{mail.id}@{self.plan.sender.rpartition('@')[2]}>"
        if self.plan.reply_to:
            out["Reply-To"] = Address(addr_spec=self.plan.reply_to)
        for key, value in _AUTOMATIC.items():
            out[key] = value
        out.set_content(mail.text)
        out.add_alternative(mail.html, subtype="html")
        page = out.get_payload(1)
        assert isinstance(page, EmailMessage)  # noqa: S101  (what was just added)
        for cid, data in mail.images.items():
            kind = picture_kind(data)
            page.add_related(data, "image", kind, cid=f"<{cid}>", filename=f"{cid}.{kind}", disposition="inline")
        return out

    def _open(self) -> smtplib.SMTP:
        plan, here = self.plan, self.plan.sender.rpartition("@")[2]  # never the name of this machine
        host = plan.host.strip("[]")
        if plan.security == "tls":
            return smtplib.SMTP_SSL(host, plan.port, local_hostname=here, timeout=TIMEOUT, context=self.tls)
        server = smtplib.SMTP(host, plan.port, local_hostname=here, timeout=TIMEOUT)
        if plan.security == "starttls":
            try:
                server.starttls(context=self.tls)
            except BaseException:
                server.close()
                raise
        return server

    def send(self, mail: Mail) -> Answer:
        # by hand: the library cuts an address longer than a line, and no mailbox follows it then
        first = "".join(f"{key}: {value}\r\n" for key, value in _stopping(mail).items())
        content = first.encode("ascii") + self.message(mail).as_bytes()
        try:
            server = self._open()
        except (ssl.SSLError, smtplib.SMTPNotSupportedError):
            return Answer(STOP, "tls", HOLD)
        except (OSError, smtplib.SMTPException):
            return Answer(AGAIN, "network")
        last = False
        try:
            if self.plan.user:
                try:
                    server.login(self.plan.user, self.password or "")
                except smtplib.SMTPAuthenticationError as error:
                    return Answer(AGAIN, "service") if error.smtp_code < 500 else Answer(STOP, "login", HOLD)
                except smtplib.SMTPNotSupportedError:
                    return Answer(STOP, "login", HOLD)
            else:
                server.ehlo_or_helo_if_needed()
            code, _ = server.mail(self.plan.sender)
            if code >= 400:
                return Answer(AGAIN, "service") if code < 500 else Answer(STOP, "sender", HOLD)
            code, said = server.rcpt(mail.to)
            if code >= 400:
                gone = _gone(code, said, bare=True)
                return Answer(AGAIN, "service") if code < 500 else Answer(NEVER, "refused", gone=gone)
            last = True  # from here on, a connection that breaks may have done its work
            code, said = server.data(content)
            if code >= 400:
                if code >= 500 and _gone(code, said, bare=False):  # some only look at the address then
                    return Answer(NEVER, "refused", gone=True)
                return Answer(AGAIN, "service") if code < 500 else Answer(NEVER, "content")
            return Answer(SENT)
        except smtplib.SMTPDataError as error:
            return Answer(AGAIN, "service") if error.smtp_code < 500 else Answer(NEVER, "content")
        except (OSError, smtplib.SMTPException):
            return Answer(UNSURE, "unsure") if last else Answer(AGAIN, "network")
        finally:
            server.close()

    def close(self) -> None:
        pass
