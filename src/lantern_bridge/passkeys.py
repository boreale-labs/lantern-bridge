# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Passkeys (WebAuthn): a sign-in without a password, held by a password manager, a phone or a security key.

They live in the entry of their person, in ``admin.json`` for an operator and ``people.json`` for an account, under
``passkeys``: a random name for the person, which says nothing of them, and for each passkey its public key, the name of
the site it was made for, and when it last served. Nothing there opens anything. The cryptography is `webauthn`'s.

A passkey is asked to check its person (a fingerprint, a face, a PIN), so it stands for the password and the code. It
serves at one name only, over https: `site` says which one a request is at. What a browser signs holds a challenge of
`Challenges`, which serves once and for one purpose.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import webauthn
from webauthn.helpers import (
    base64url_to_bytes,
    bytes_to_base64url,
    decode_credential_public_key,
    decoded_public_key_to_cryptography,
    options_to_json,
)
from webauthn.helpers.cose import COSEAlgorithmIdentifier
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    CredentialDeviceType,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from lantern_bridge.second import Kept

#: How long the browser may take from the page to its answer. A sign-in page left open asks for a new challenge before.
CHALLENGE_SECONDS = 20 * 60
MOST = 10  # passkeys of one person
NAME = 60  # characters of a passkey's name
_TIMEOUT = 5 * 60 * 1000  # milliseconds the browser leaves a person to find their phone or their key
#: Post-quantum signatures first, for the managers that make them (1Password does), then what every other one makes.
_ALGORITHMS = [
    COSEAlgorithmIdentifier.ML_DSA_65,
    COSEAlgorithmIdentifier.ML_DSA_44,
    COSEAlgorithmIdentifier.EDDSA,
    COSEAlgorithmIdentifier.ECDSA_SHA_256,
    COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
]
#: Who made a passkey, by the public id of its maker (https://github.com/passkeydeveloper/passkey-authenticator-aaguids):
#: its first name, that the person may change. A maker may write any id, so this decides nothing.
MAKERS = {
    "bada5566-a7aa-401f-bd96-45619a55120d": "1Password",
    "fbfc3007-154e-4ecc-8c0b-6e020557d7bd": "Apple Passwords",
    "dd4ec289-e01d-41c9-bb89-70fa845d4bf2": "Apple Passwords",
    "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4": "Google Password Manager",
    "adce0002-35bc-c60a-648b-0b25f1f05503": "Chrome, Mac",
    "771b48fd-d3d4-4f74-9232-fc157ab0507a": "Edge, Mac",
    "08987058-cadc-4b81-b6e1-30de50dcbe96": "Windows Hello",
    "9ddd1817-af5a-4672-a2b9-3e3dd95000a9": "Windows Hello",
    "6028b017-b1d4-4c02-b4b3-afcdafc96bb2": "Windows Hello",
    "d3452668-01fd-4c12-926c-83a4204853aa": "Microsoft Password Manager",
    "53414d53-554e-4700-0000-000000000000": "Samsung Pass",
    "d548826e-79b4-db40-a3d8-11116f7e8349": "Bitwarden",
    "531126d6-e717-415c-9320-3d9aa6981239": "Dashlane",
    "50726f74-6f6e-5061-7373-50726f746f6e": "Proton Pass",
    "b84e4048-15dc-4dd0-8640-f4f60813c8af": "NordPass",
    "0ea242b4-43c4-4a1b-8b17-dd6d0b6baec6": "Keeper",
    "f3809540-7f14-49c1-a8b3-8f813b225541": "Enpass",
    "b78a0a55-6ef8-d246-a042-ba0f6d55050c": "LastPass",
    "fdb141b2-5d84-443e-8a35-4698c205a502": "KeePassXC",
    "eaecdef2-1c31-5634-8639-f1cbd9c00a08": "KeePassDX",
}


# -- where a passkey serves -------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Site:
    rp: str  # the name a passkey is made for
    origin: str  # what the browser says of the page it was used on


def site(addresses: Iterable[tuple[bool, str]], origin: str | None = None) -> Site | None:
    """The site of a request, from the addresses the server knows it by (whether over https, host and port); None when
    no browser makes a passkey there: over http, but on the machine itself, or by an address in numbers. `origin`, what
    the browser says of itself, only chooses among them."""
    found = []
    for secure, address in addresses:
        try:
            parts = urlsplit(f"//{address.strip().lower()}")
            name, port = parts.hostname or "", parts.port
        except ValueError:
            continue
        own = name == "localhost" or name.endswith(".localhost")
        if not name or _is_number(name) or not (secure or own):
            continue
        scheme = "https" if secure else "http"
        shown = "" if port in (None, 443 if secure else 80) else f":{port}"
        found.append(Site(name, f"{scheme}://{name}{shown}"))
    return next((one for one in found if one.origin == origin), found[0] if found else None)


def _is_number(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


# -- the challenges ---------------------------------------------------------------------------------------------------


class Challenges:
    """What a browser signs: made without keeping anything, so that nobody fills the memory by opening the sign-in
    page; only one that served is remembered, until it would have ended. Each is for one purpose."""

    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._served: dict[bytes, float] = {}

    def _seal(self, head: bytes, purpose: str) -> bytes:
        return hmac.digest(self._key, head + purpose.encode("utf-8", "surrogatepass"), "sha256")

    def make(self, purpose: str) -> bytes:
        head = secrets.token_bytes(16) + int(time.monotonic() + CHALLENGE_SECONDS).to_bytes(8, "big")
        return head + self._seal(head, purpose)

    def good(self, challenge: bytes, purpose: str) -> bool:
        head, seal = challenge[:24], challenge[24:]
        if not secrets.compare_digest(seal, self._seal(head, purpose)):
            return False
        return int.from_bytes(head[16:], "big") > time.monotonic() and challenge not in self._served

    def serve(self, challenge: bytes) -> bool:
        """Uses a good one up; False when another request just did."""
        now = time.monotonic()
        with self._lock:
            self._served = {c: ends for c, ends in self._served.items() if ends > now}
            if challenge in self._served:
                return False
            self._served[challenge] = now + CHALLENGE_SECONDS
            return True


#: Of the whole process: a change of the settings makes the pages again, and a page left open goes on.
CHALLENGES = Challenges()


# -- what the browser sends back --------------------------------------------------------------------------------------


class PasskeyError(Exception):
    """An answer of a browser that opens nothing. Its text is for the log."""


@dataclass(frozen=True, slots=True)
class Answer:
    """A credential as the page sends it (`static/passkeys.js`): JSON, everything in base64url."""

    id: str
    challenge: bytes
    document: dict[str, Any]


def read(raw: str) -> Answer:
    try:
        said = json.loads(raw)
        ident, response = str(said["id"]), dict(said["response"])
        signed = json.loads(base64url_to_bytes(response["clientDataJSON"]))
        challenge = base64url_to_bytes(signed["challenge"])
        if bytes_to_base64url(base64url_to_bytes(ident)) != ident:
            raise ValueError("an id written another way")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise PasskeyError(f"not a credential ({type(error).__name__})") from error
    document = {"id": ident, "rawId": ident, "type": "public-key", "response": response, "clientExtensionResults": {}}
    return Answer(ident, challenge, document)


# -- the passkeys of a person -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Passkey:
    id: str
    rp: str
    name: str
    added: float
    used: float | None
    synced: bool  # its maker keeps a copy: losing the device does not lose it
    transports: tuple[str, ...] = ()

    @property
    def form(self) -> str:
        """Its name in the forms of the pages: a credential's own can be a thousand characters."""
        return _form(self.id)


def _form(ident: str) -> str:
    return hashlib.sha256(ident.encode()).hexdigest()[:16]


class Keyring[Who](Kept[Who]):
    """The passkeys of the entries of a store, beside their second factor."""

    def _people(self) -> list[dict[str, Any]]:
        """Every entry of the file, as it is now."""
        raise NotImplementedError

    @staticmethod
    def _held(entry: dict[str, Any] | None) -> list[dict[str, Any]]:
        kept = (entry or {}).get("passkeys")
        held = kept.get("held") if isinstance(kept, dict) else None
        return [one for one in held if isinstance(one, dict) and one.get("id")] if isinstance(held, list) else []

    def passkeys(self, who: Who) -> list[Passkey]:
        """The oldest first."""
        return [
            Passkey(
                str(one["id"]),
                str(one.get("rp", "")),
                str(one.get("name", "")),
                float(one.get("added") or 0),
                float(one["used"]) if one.get("used") else None,
                bool(one.get("synced")),
                tuple(str(t) for t in one.get("transports") or ()),
            )
            for one in self._held(self._entry(who))
        ]

    def passkey_user(self, who: Who) -> str | None:
        """The random name a manager keeps this person's passkeys under; None before the first one."""
        kept = (self._entry(who) or {}).get("passkeys")
        return str(kept["user"]) if isinstance(kept, dict) and kept.get("user") else None

    def any_passkey(self, rp: str) -> bool:
        return any(one.get("rp") == rp for entry in self._people() for one in self._held(entry))

    def holder(self, ident: str, rp: str) -> str | None:
        """The name of who has this passkey of this site."""
        for entry in self._people():
            if any(one["id"] == ident and one.get("rp") == rp for one in self._held(entry)):
                return str(entry["name"])
        return None

    def ask_new(self, who: Who, at: Site, purpose: str, *, server: str, label: str, person: str) -> str:
        """What the browser needs to make a passkey, in JSON. The person's random name is kept from the first time."""
        user = self.passkey_user(who)
        if user is None:
            user = bytes_to_base64url(secrets.token_bytes(32))
            with self._editing(who) as entry:
                if entry is not None:
                    entry["passkeys"] = {"user": user, "held": self._held(entry)}
        return options_to_json(
            webauthn.generate_registration_options(
                rp_id=at.rp,
                rp_name=server,
                user_id=base64url_to_bytes(user),
                user_name=label,
                user_display_name=person,
                challenge=CHALLENGES.make(purpose),
                timeout=_TIMEOUT,
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED,
                    user_verification=UserVerificationRequirement.REQUIRED,
                ),
                exclude_credentials=self._described(who, at),
                supported_pub_key_algs=_ALGORITHMS,
            )
        )

    def ask(self, at: Site, purpose: str, who: Who | None = None) -> str:
        """What the browser needs to use one, in JSON: any of this site, or one of this person's."""
        return options_to_json(
            webauthn.generate_authentication_options(
                rp_id=at.rp,
                challenge=CHALLENGES.make(purpose),
                timeout=_TIMEOUT,
                allow_credentials=self._described(who, at) if who is not None else [],
                user_verification=UserVerificationRequirement.REQUIRED,
            )
        )

    def _described(self, who: Who, at: Site) -> list[PublicKeyCredentialDescriptor]:
        known = {t.value: t for t in AuthenticatorTransport}
        return [
            PublicKeyCredentialDescriptor(
                id=base64url_to_bytes(one.id), transports=[known[t] for t in one.transports if t in known] or None
            )
            for one in self.passkeys(who)
            if one.rp == at.rp
        ]

    def add_passkey(self, who: Who, at: Site, raw: str, purpose: str, name: str) -> Passkey:
        """Keeps a passkey that was just made. `name`: how to call one whose maker is not known. PasskeyError: it is
        not kept."""
        answer = read(raw)
        if not CHALLENGES.good(answer.challenge, purpose):
            raise PasskeyError("its challenge has ended")
        try:
            made = webauthn.verify_registration_response(
                credential=answer.document,
                expected_challenge=answer.challenge,
                expected_rp_id=at.rp,
                expected_origin=at.origin,
                require_user_verification=True,
                supported_pub_key_algs=_ALGORITHMS,
            )
            # a key that this machine could not check a signature with later is refused now
            decoded_public_key_to_cryptography(decode_credential_public_key(made.credential_public_key))
        except Exception as error:  # the library reads what a stranger wrote: whatever it raises, nothing is kept
            raise PasskeyError(str(error)) from error
        ident = bytes_to_base64url(made.credential_id)
        if self.holder(ident, at.rp) is not None or not CHALLENGES.serve(answer.challenge):
            raise PasskeyError("it is here already")
        said = answer.document["response"].get("transports")
        with self._editing(who) as entry:
            kept = entry.get("passkeys") if entry is not None else None
            if entry is None or not isinstance(kept, dict) or len(held := self._held(entry)) >= MOST:
                raise PasskeyError("there is no room for it")
            first = MAKERS.get(made.aaguid, name)[:NAME]
            names, called, n = {one.get("name") for one in held}, first, 2
            while called in names:
                called, n = f"{first} {n}", n + 1
            new = {
                "id": ident,
                "key": bytes_to_base64url(made.credential_public_key),
                "rp": at.rp,
                "name": called,
                "added": time.time(),
                "count": made.sign_count,
                "synced": made.credential_device_type == CredentialDeviceType.MULTI_DEVICE,
                "transports": [str(t)[:20] for t in said[:8]] if isinstance(said, list) else [],
            }
            kept["held"] = [*held, new]
        return self.passkeys(who)[-1]

    def try_passkey(self, who: Who, at: Site, answer: Answer, purpose: str) -> None:
        """Whether this person just used one of theirs; it is used up. PasskeyError: no."""
        if not CHALLENGES.good(answer.challenge, purpose):
            raise PasskeyError("its challenge has ended")
        with self._editing(who) as entry:
            held = self._held(entry)
            found = next((one for one in held if one["id"] == answer.id and one.get("rp") == at.rp), None)
            if found is None:
                raise PasskeyError("it is not one of theirs")
            try:
                seen = webauthn.verify_authentication_response(
                    credential=answer.document,
                    expected_challenge=answer.challenge,
                    expected_rp_id=at.rp,
                    expected_origin=at.origin,
                    credential_public_key=base64url_to_bytes(str(found.get("key", ""))),
                    credential_current_sign_count=int(found.get("count") or 0),
                    require_user_verification=True,
                )
            except Exception as error:  # as above
                raise PasskeyError(str(error)) from error
            if not CHALLENGES.serve(answer.challenge):
                raise PasskeyError("its challenge has served")
            found.update(count=seen.new_sign_count, used=time.time())

    def rename_passkey(self, who: Who, form: str, name: str) -> bool:
        name = " ".join(name.split())[:NAME]
        with self._editing(who) as entry:
            for one in self._held(entry):
                if name and name.isprintable() and _form(one["id"]) == form:
                    one["name"] = name
                    return True
        return False

    def remove_passkey(self, who: Who, form: str) -> bool:
        with self._editing(who) as entry:
            held = self._held(entry)
            left = [one for one in held if _form(one["id"]) != form]
            if entry is None or len(left) == len(held):
                return False
            entry["passkeys"]["held"] = left
        return True

    def reset(self, who: Who, by: str) -> tuple[bool, int]:
        """For somebody who lost what they sign in with: the second factor and every passkey go, the sessions end, and
        the person is told. Whether there was a second factor, and how many passkeys. `by`: the operator, "" from the
        machine."""
        had = self.turn_off(who, by=by)
        with self._editing(who) as entry:
            held = self._held(entry)
            if entry is not None and held:
                entry["passkeys"]["held"] = []
                self._tell(entry, "passkeys", by)
                self._end_sessions(who, entry, None)
        return had, len(held)
