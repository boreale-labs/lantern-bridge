# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the domain of the sender says in the DNS, which decides whether a mailbox takes the messages or calls them
spam: who may send for it (SPF), the key that signs them (DKIM), and what to do with the others (DMARC).

The bridge reads it itself, so a key of Resend that can only send is enough: the safest one to give it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import dns.exception
import dns.resolver
from dns.rdtypes.txtbase import TXTBase

SECONDS = 5.0
#: Found, not there, found but of no use, not known (the DNS did not answer, or nobody can tell from here).
GOOD, MISSING, WEAK, UNKNOWN = "good", "missing", "weak", "unknown"

#: The texts of a name; an empty list when it has none; None when the DNS does not answer.
Lookup = Callable[[str], Sequence[str] | None]


@dataclass(frozen=True, slots=True)
class Record:
    kind: str  # "SPF", "DKIM", "DMARC"
    name: str  # where it was looked for
    state: str


def texts(name: str) -> list[str] | None:
    try:
        answer = dns.resolver.resolve(name, "TXT", lifetime=SECONDS, search=False)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []
    except (dns.exception.DNSException, OSError):
        return None
    return [b"".join(r.strings).decode("ascii", "replace") for r in answer if isinstance(r, TXTBase)]


def _tag(text: str, tag: str) -> str:
    """The value of a tag of a DKIM or DMARC record (`p=reject`)."""
    for part in text.split(";"):
        key, _, value = part.partition("=")
        if key.strip().lower() == tag:
            return "".join(value.split())
    return ""


def _state(found: Sequence[str] | None, good: Callable[[str], bool]) -> str:
    if found is None:
        return UNKNOWN
    return GOOD if any(map(good, found)) else MISSING


def _dmarc(domain: str, lookup: Lookup) -> Record:
    """The record of the domain, or of the nearest one above it that has one."""
    labels = domain.split(".")
    for start in range(max(len(labels) - 1, 1)):
        name = "_dmarc." + ".".join(labels[start:])
        found = lookup(name)
        if found is None:
            return Record("DMARC", name, UNKNOWN)
        if one := next((t for t in found if t.lower().replace(" ", "").startswith("v=dmarc1")), None):
            return Record("DMARC", name, GOOD if _tag(one, "p").lower() in ("quarantine", "reject") else WEAK)
    return Record("DMARC", f"_dmarc.{domain}", MISSING)


def check(domain: str, way: str, lookup: Lookup = texts) -> list[Record]:
    """The three records of a sender's domain. With Resend, where Resend asks for them: its own `send` name for SPF, its
    `resend` key for DKIM. Another service chooses the name of its key, which only its own pages say."""
    spf = f"send.{domain}" if way == "resend" else domain
    out = [Record("SPF", spf, _state(lookup(spf), lambda t: t.lower().startswith("v=spf1")))]
    if way == "resend":
        key = f"resend._domainkey.{domain}"
        out.append(Record("DKIM", key, _state(lookup(key), lambda t: bool(_tag(t, "p")))))
    else:
        out.append(Record("DKIM", f"*._domainkey.{domain}", UNKNOWN))
    return [*out, _dmarc(domain, lookup)]
