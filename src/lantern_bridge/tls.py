# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The key of the server's HTTPS certificate. A reverse proxy ends the TLS in front of the bridge, so the settings
say which certificate it serves."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from lantern.spki import CertificateError, short, spki_sha256

from lantern_bridge.config import Config

log = logging.getLogger("lantern_bridge.tls")

_PEM = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.S)


def server_spki(config: Config) -> str | None:
    """The whole fingerprint of the server's TLS key (SHA-256, lower-case hex), which the link of an invitation carries
    (spec § 5.5); None when the settings do not say it. The certificate is read each time: it is renewed without the
    bridge being told, and the first one of the file is the server's own."""
    if config.tls_spki is not None:
        return config.tls_spki.lower()
    if config.tls_certificate is None:
        return None
    try:
        found = _PEM.search(Path(config.tls_certificate).read_text(encoding="ascii", errors="replace"))
        if found is None:
            raise CertificateError("no PEM certificate in it")
        return spki_sha256(found.group(0)).lower()
    except (OSError, ValueError) as error:  # CertificateError is a ValueError
        log.warning("the certificate of `tls_certificate` cannot be read: %s", type(error).__name__)
        return None


def server_key(config: Config) -> str | None:
    """The short fingerprint of the same key (`3F9A 1C07 B2E4 55D0`), which the approval page shows next to the code
    (spec § 5.3)."""
    whole = server_spki(config)
    return short(whole) if whole is not None else None
