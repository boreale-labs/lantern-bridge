# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Push: the message a browser can read, the key that signs it, who it may be sent to, and the file that keeps the
devices."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import stat
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS

from lantern_bridge.admin.i18n import counter
from lantern_bridge.notices import ACCOUNT, SEVERAL, Reader
from lantern_bridge.push import (
    MAX_DEVICES,
    DeviceStore,
    Push,
    _raw,
    allowed,
    b64d,
    b64e,
    decrypt,
    encrypt,
    vapid_header,
)
from lantern_bridge.sealing import Sealer

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"


def _unspace(text: str) -> bytes:
    return b64d("".join(text.split()))


def _browser() -> tuple[ECC.EccKey, bytes, bytes]:
    """What a browser holds for a subscription: its key pair and its authentication secret."""
    key = ECC.generate(curve="P-256")
    return key, _raw(key), os.urandom(16)


def test_the_message_is_the_one_of_the_example_of_rfc_8291() -> None:
    ua_private = ECC.construct(
        curve="P-256", d=int.from_bytes(_unspace("q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"), "big")
    )
    as_private = ECC.construct(
        curve="P-256", d=int.from_bytes(_unspace("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big")
    )
    ua_public = _unspace("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4")
    auth = _unspace("BTBZMqHH6r4Tts7J_aSIgg")
    expected = _unspace(
        """DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml
        mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT
        pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"""
    )
    assert _raw(ua_private) == ua_public
    plaintext = b"When I grow up, I want to be a watermelon"
    sent = encrypt(plaintext, ua_public, auth, salt=_unspace("DGv6ra1nlYgDCS1FRnbzlw"), as_private=as_private)
    assert sent == expected  # byte for byte: what a real browser would decrypt
    assert decrypt(expected, ua_private, auth) == plaintext


def test_a_message_is_for_one_browser_only_and_a_long_one_is_refused() -> None:
    key, public, auth = _browser()
    message = encrypt(b"hello", public, auth)
    assert decrypt(message, key, auth) == b"hello"
    assert encrypt(b"hello", public, auth) != message  # a new salt and a new key each time
    other, _, _ = _browser()
    with pytest.raises(ValueError):
        decrypt(message, other, auth)  # another browser cannot read it
    with pytest.raises(ValueError):
        decrypt(message, key, os.urandom(16))  # nor with another authentication secret
    with pytest.raises(ValueError):
        encrypt(b"x" * 3994, public, auth)  # the most a push service takes in one record
    with pytest.raises(ValueError):
        encrypt(b"hello", b"\x04" + bytes(64), auth)  # a point that is not on the curve


def test_the_header_of_the_bridge_is_signed_for_the_push_service_it_calls() -> None:
    key = ECC.generate(curve="P-256")
    header = vapid_header(key, "https://updates.push.services.mozilla.com/wpush/v2/xyz", now=1_000_000)
    assert header.startswith("vapid t=") and f", k={b64e(_raw(key))}" in header
    token = header.removeprefix("vapid t=").split(",")[0]
    head, claims, signature = token.split(".")
    assert json.loads(b64d(head)) == {"typ": "JWT", "alg": "ES256"}
    body = json.loads(b64d(claims))
    assert body["aud"] == "https://updates.push.services.mozilla.com" and body["exp"] == 1_000_000 + 12 * 3600
    assert body["sub"].startswith("https://")  # a contact, and no e-mail address
    DSS.new(key, "fips-186-3").verify(SHA256.new(f"{head}.{claims}".encode()), b64d(signature))  # raises if wrong
    assert len(b64d(signature)) == 64


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://fcm.googleapis.com/fcm/send/x",
        "https://updates.push.services.mozilla.com/wpush/v2/x",
        "https://wns2-par02p.notify.windows.com/w/?token=x",
        "https://web.push.apple.com/x",
    ],
)
def test_the_push_services_of_the_browsers_are_the_only_ones_called(endpoint: str) -> None:
    assert allowed(endpoint)


@pytest.mark.parametrize(
    "endpoint",
    [
        "",
        "http://fcm.googleapis.com/fcm/send/x",  # not https
        "https://127.0.0.1/x",
        "https://localhost/x",
        "https://192.168.1.10/x",
        "https://169.254.169.254/latest/meta-data",
        "https://evilfcm.googleapis.com/x",  # not a subdomain
        "https://fcm.googleapis.com.evil.example/x",
        "https://fcm.googleapis.com@evil.example/x",  # the host is what follows the @
        "https://user:pw@fcm.googleapis.com/x",
        "https://fcm.googleapis.com:8443/x",
        "https://fcm.googleapis.com/" + "a" * 1100,
        "ftp://fcm.googleapis.com/x",
    ],
)
def test_no_other_address_is_reached(endpoint: str) -> None:
    assert not allowed(endpoint)


LEA = Reader(ACCOUNT, "lea", "2026-12-01T00:00:00Z")
ZOE = Reader(ACCOUNT, "zoe", "2026-12-01T00:00:00Z")


def _push(tmp_path: Path, calls: list[httpx.Request], status: int | Callable[[], int] = 201, **kw: object) -> Push:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status() if callable(status) else status)

    store = DeviceStore(tmp_path / "push.sqlite3", Sealer(tmp_path))
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return Push(store, "Test shelf", client=client, counter=counter, **kw)  # type: ignore[arg-type]


def _subscribe(
    push: Push, who: Reader = LEA, endpoint: str = ENDPOINT, lang: str = "en"
) -> tuple[ECC.EccKey, bytes, str]:
    key, public, auth = _browser()
    kept = push.subscribe(
        who, endpoint, b64e(public), b64e(auth), title="Chrome, Android", lang=lang, origin="https://bridge.example.org"
    )
    assert kept is not None
    return key, auth, kept[0]


def _until(true: Callable[[], object]) -> None:
    end = time.monotonic() + 5
    while not true():
        assert time.monotonic() < end, "it never came"
        time.sleep(0.01)


def test_the_key_and_the_devices_survive_a_restart_and_the_file_gives_none_of_them(tmp_path: Path) -> None:
    push = _push(tmp_path, [])
    key = push.public_key()
    assert key is not None and len(b64d(key)) == 65
    _, auth, ident = _subscribe(push)
    push.close()
    again = _push(tmp_path, [])
    assert again.public_key() == key
    (device,) = again.store.of(LEA)
    assert (device.id, device.endpoint, device.auth) == (ident, ENDPOINT, b64e(auth))
    assert ENDPOINT not in repr(device) and b64e(auth) not in repr(device)
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("push.sqlite3*"))
    assert b"googleapis" not in raw and b64e(auth).encode() not in raw  # sealed


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_file_is_private(tmp_path: Path) -> None:
    push = _push(tmp_path, [])
    _subscribe(push)
    assert {stat.S_IMODE(p.stat().st_mode) for p in tmp_path.glob("*") if p.is_file()} == {0o600}


def test_a_file_of_a_newer_schema_is_left_alone_and_push_stays_off(tmp_path: Path) -> None:
    path = tmp_path / "push.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 2")
        db.execute("CREATE TABLE later (x)")
    before = path.read_bytes()
    push = _push(tmp_path, [])
    assert not push.on and push.public_key() is None and not push.ready(LEA)
    assert push.subscribe(LEA, ENDPOINT, "x", "y", title="") is None
    push.send(LEA, "message", {}, "k")  # nothing is sent, nothing fails
    assert path.read_bytes() == before


def test_without_the_key_that_sealed_them_the_devices_start_again(tmp_path: Path) -> None:
    push = _push(tmp_path, [])
    before = push.public_key()
    _subscribe(push)
    push.close()
    (tmp_path / "seal.key").unlink()
    again = _push(tmp_path, [])
    assert again.public_key() not in (None, before) and again.store.of(LEA) == [] and not again.ready(LEA)


def test_a_subscription_must_be_a_real_one(tmp_path: Path) -> None:
    push = _push(tmp_path, [])
    _, public, auth = _browser()

    def keep(endpoint: str, p256dh: str, secret: str) -> tuple[str, bool] | None:
        return push.subscribe(LEA, endpoint, p256dh, secret, title="x")

    assert keep("https://evil.example/x", b64e(public), b64e(auth)) is None
    assert keep(ENDPOINT, b64e(b"\x04" + bytes(64)), b64e(auth)) is None  # not on the curve
    assert keep(ENDPOINT, b64e(public), b64e(b"short")) is None
    assert keep(ENDPOINT, "!!!", b64e(auth)) is None
    assert not push.ready(LEA)
    first = keep(ENDPOINT, b64e(public), b64e(auth))
    assert first is not None and first[1]
    assert keep(ENDPOINT, b64e(public), b64e(auth)) == (first[0], False)  # renewed, not doubled


def test_a_person_has_so_many_devices_and_the_one_not_heard_of_makes_room(tmp_path: Path) -> None:
    push = _push(tmp_path, [])
    for n in range(MAX_DEVICES + 3):
        _subscribe(push, endpoint=f"https://fcm.googleapis.com/fcm/send/{n}")
    _subscribe(push, ZOE, "https://fcm.googleapis.com/fcm/send/zoe")
    kept = {d.endpoint.rsplit("/", 1)[1] for d in push.store.of(LEA)}
    assert len(kept) == MAX_DEVICES and "0" not in kept and str(MAX_DEVICES + 2) in kept
    assert len(push.store.of(ZOE)) == 1


def test_a_device_is_its_persons_alone(tmp_path: Path) -> None:
    push = _push(tmp_path, [])
    _, _, ident = _subscribe(push)
    assert not push.store.drop(ZOE, ident) and not push.store.rename(ZOE, ident, "mine")
    again = Reader(ACCOUNT, "lea", "2026-12-24T00:00:00Z")  # the name, given again to somebody else
    assert push.store.of(again) == [] and not push.store.owns(again, ENDPOINT) and push.store.owns(LEA, ENDPOINT)
    assert push.store.rename(LEA, ident, "My phone") and push.store.of(LEA)[0].name == "My phone"
    _subscribe(push, ZOE)  # somebody else turns them on in the same browser: it is theirs now
    assert push.store.of(LEA) == [] and len(push.store.of(ZOE)) == 1
    push.store.forget_name(ACCOUNT, "zoe")
    assert push.store.everyone() == []


def test_each_device_is_told_in_its_language_without_a_name(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    calls: list[httpx.Request] = []
    push = _push(tmp_path, calls)
    english = _subscribe(push, endpoint="https://fcm.googleapis.com/fcm/send/en")
    french = _subscribe(push, endpoint="https://updates.push.services.mozilla.com/wpush/v2/fr", lang="fr")
    _subscribe(push, ZOE, "https://fcm.googleapis.com/fcm/send/zoe")
    with caplog.at_level(logging.DEBUG):
        push.send(LEA, "games", {"games": "0100ABCD00020000", "name": "Moss Garden", "count": "2"}, "k")
        _until(lambda: len(calls) == 2)
        push.close()
    by_host = {request.url.host: request for request in calls}
    for host, (key, auth, _), lang in (
        ("fcm.googleapis.com", english, "en"),
        ("updates.push.services.mozilla.com", french, "fr"),
    ):
        request = by_host[host]
        assert request.headers["content-encoding"] == "aes128gcm" and request.headers["urgency"] == "normal"
        assert request.headers["authorization"].startswith("vapid t=") and int(request.headers["ttl"]) > 0
        text = decrypt(request.content, key, auth).decode()
        message = json.loads(text)
        assert message == {
            "web_push": 8030,
            "notification": {
                "title": "Test shelf",
                "body": counter(lang)("A new game is in the library.", "{count} new games are in the library.", 2),
                "navigate": "https://bridge.example.org/account/notifications",
                "lang": lang,
                "tag": "lb-games",
            },
        }
        assert "Moss Garden" not in text and "0100ABCD" not in text
    assert "fcm/send/en" not in caplog.text and "wpush/v2/fr" not in caplog.text  # an address is a capability


def test_what_is_urgent_says_so_and_several_things_are_one_notification(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    push = _push(tmp_path, calls)
    key, auth, _ = _subscribe(push)
    push.send(LEA, "security", {"count": "1"}, "a")
    _until(lambda: len(calls) == 1)
    push.send(LEA, SEVERAL, {"count": "3"}, "b")
    _until(lambda: len(calls) == 2)
    push.close()
    assert [r.headers["urgency"] for r in calls] == ["high", "normal"]
    said = json.loads(decrypt(calls[1].content, key, auth))["notification"]
    assert said["body"] == "3 things are new." and said["navigate"].endswith("/account/notifications")


def test_a_device_the_browser_dropped_is_removed(tmp_path: Path) -> None:
    push = _push(tmp_path, [], status=410)
    _subscribe(push)
    push.send(LEA, "message", {"count": "1"}, "k")
    _until(lambda: not push.ready(LEA))


def test_a_push_service_that_fails_is_tried_again_and_the_device_kept(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    push = _push(tmp_path, calls, status=lambda: 503 if len(calls) < 3 else 201, steps=(0.01, 0.01, 0.01))
    _subscribe(push)
    push.send(LEA, "message", {"count": "1"}, "k")
    _until(lambda: push.store.of(LEA)[0].told)
    assert len(calls) == 3 and push.error is None
    calls.clear()
    push = _push(tmp_path, calls, status=503, steps=(0.01,))
    push.send(LEA, "message", {"count": "1"}, "k")
    _until(lambda: len(calls) == 2)
    push.close()
    assert len(calls) == 2 and push.error == "503"


@pytest.mark.parametrize(
    ("status", "said"), [(201, None), (410, "gone"), (429, "busy"), (500, "busy"), (403, "failed")]
)
def test_a_trial_says_how_it_went(tmp_path: Path, status: int, said: str | None) -> None:
    push = _push(tmp_path, [], status=status)
    _subscribe(push)
    assert push.test(push.store.of(LEA)[0], "It works.", "/account/notifications") == said
    assert push.ready(LEA) == (status != 410)


def test_after_it_closed_a_notice_is_not_an_error(tmp_path: Path) -> None:
    push = _push(tmp_path, [])
    _subscribe(push)
    push.close()
    push.send(LEA, "message", {"count": "1"}, "k")
