# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""*Settings > Backup*, the copies off this machine (offsite.py): what the form says, what trying the destination found,
and what may be agreed to then."""

from __future__ import annotations

import sqlite3
import tempfile
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

from lantern_bridge import addresses, backup, complete, offsite, remote
from lantern_bridge.config import Config, ConfigError, Offsite, parse_offsite

#: Why a call to the destination did not work -> what a page says.
REASONS = {
    "dns": "This name leads nowhere.",
    "connect": "Nothing answers at this address.",
    "timeout": "The server took too long to answer.",
    "tls": "The secure connection failed.",
    "certificate": "No authority vouches for the certificate of this server.",
    "refused": "The server refused the user or the password.",
    "redirect": "The server sends elsewhere: write the address it sends to.",
    "not_found": "The folder or the bucket is not there.",
    "full": "There is no room left there.",
    "too_large": "The server does not take a file this large.",
    "status": "The server answered something unexpected.",
    "protocol": "The server answered something unexpected.",
    addresses.NOT_AGREED: "This address is on your local network: agree to it first.",
    addresses.ITSELF: "This address is the bridge itself.",
    addresses.NOT_HTTPS: "Over the internet, the address has to be https.",
    addresses.FORBIDDEN: "The bridge does not call this address.",
    "host_key": "This SFTP server is not known yet: compare its fingerprint, then trust it.",
    "host_key_changed": "The key of this SFTP server changed: compare its fingerprint before you trust it again.",
    "private_key": "This private key cannot be read. Its passphrase goes in the password field.",
    "mismatch": "What was read back is not what was sent.",
    "local": "The copy could not be read on this machine.",
    "no_copy": "There is no copy there yet.",
}
OTHER = "The server answered something unexpected."
KIND_NAMES = (("s3", "S3"), ("webdav", "WebDAV (Nextcloud…)"), ("sftp", "SFTP"))
#: What a person may agree to after a try.
AGREE = ("pin", "host_key", "agreed")


def reason(why: str) -> str:
    return REASONS.get(why, OTHER)


@dataclass(frozen=True, slots=True)
class Tried:
    """What trying the destination found: `why` is None when all is well."""

    why: str | None = None
    agree: str | None = None  # one of AGREE
    values: tuple[str, ...] = ()

    @property
    def said(self) -> str:
        return reason(self.why) if self.why else "The destination takes copies, gives them back and lets old ones go."


def _agreement(why: str) -> str | None:
    return {"certificate": "pin", "host_key": "host_key", "host_key_changed": "host_key"}.get(
        why, "agreed" if why == addresses.NOT_AGREED else None
    )


def try_out(sender: offsite.Sender) -> Tried:
    try:
        with (
            tempfile.TemporaryDirectory(prefix=".copying-", dir=sender.state_dir) as scratch,
            closing(sender.open()) as store,
        ):
            offsite.probe(store, Path(scratch))
    except remote.StoreError as error:
        return Tried(error.why, _agreement(error.why) if error.seen else None, error.seen)
    except OSError:
        return Tried("local")
    sender.state.set(failed=None)  # what waits leaves now, without waiting for the next try
    sender.wake.set()
    return Tried()


def check(sender: offsite.Sender, private: str) -> None:
    """Fetches this bridge's newest copy from the destination and restores it in a scratch folder."""
    with tempfile.TemporaryDirectory(prefix=".copying-", dir=sender.state_dir) as scratch:
        with closing(sender.open()) as store:  # closed before the restoration, which takes its time
            fetched = offsite.fetch(store, Path(scratch), sender.mark)
        complete.check(fetched.copy, sender.state_dir, private)


def plan_of(config: Config, fields: Mapping[str, str]) -> Offsite:
    """The destination a form describes. Another address drops what was agreed to for the one before."""
    before = config.backup.offsite
    kind, url = fields.get("kind", ""), fields.get("url", "").strip()
    same = before is not None and before.kind == kind and before.url == url
    keep = fields.get("keep", "").strip()
    table: dict[str, object] = dict(before.table()) if same and before is not None else {}
    table |= {
        "kind": kind,
        "url": url,
        "user": fields.get("user", ""),
        "region": fields.get("region", "") or "us-east-1",
        "keep": int(keep) if keep.isdigit() else keep or 7,
    }
    plan = parse_offsite(table)
    assert plan is not None  # noqa: S101 (a table gives a plan)
    return plan


def agreed(plan: Offsite, what: str, value: str) -> Offsite:
    if what == "pin":
        return replace(plan, pin=value)
    if what == "host_key":
        return replace(plan, host_key=value)
    if what == "agreed":
        return replace(plan, agreed=tuple(dict.fromkeys((*plan.agreed, *value.split()))))
    raise ConfigError("nothing to agree to")


#: What a restoration or a check may raise.
FAILS = (backup.BackupError, remote.StoreError, OSError, sqlite3.Error)
