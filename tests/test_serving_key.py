# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The key read at the bridge's own https address: an address of the settings only, and in doubt nothing."""

from __future__ import annotations

import ssl
from dataclasses import replace
from typing import Any

import httpx
from lantern.spki import short, spki_sha256
from lantern.uid import new_uid

from lantern_bridge.config import Config
from lantern_bridge.serving_key import ServingKey
from test_pair_page import CERTIFICATE

DER = ssl.PEM_cert_to_DER_cert(CERTIFICATE)


class _Stream:
    def get_extra_info(self, name: str) -> Any:
        return self if name == "ssl_object" else None

    def getpeercert(self, binary_form: bool = False) -> bytes:
        return DER


def _config(site: str = "https://games.example.org", **settings: Any) -> Config:
    config = Config(uid=new_uid(), name="Test shelf", atlas=False, **settings)
    config.mail = replace(config.mail, site=site)
    return config


def _answers(config: Config, uid: str | None = None, status: int = 200) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "games.example.org"
        return httpx.Response(status, json={"uid": uid or config.uid}, extensions={"network_stream": _Stream()})

    return httpx.MockTransport(answer)


def test_the_key_of_its_own_address_is_read() -> None:
    config = _config()
    watch = ServingKey(config, transport=_answers(config))
    assert watch.read() == short(spki_sha256(DER))
    assert watch.host == "games.example.org"


def test_in_doubt_nothing_is_kept() -> None:
    config = _config()
    assert ServingKey(config, transport=_answers(config, uid="another")).read() is None
    assert ServingKey(config, transport=_answers(config, status=502)).read() is None

    def silent(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("certificate verify failed")

    assert ServingKey(config, transport=httpx.MockTransport(silent)).read() is None


def test_nothing_is_asked_without_an_https_address_or_with_a_certificate_named() -> None:
    assert ServingKey(_config(site="")).address is None
    assert ServingKey(_config(tls_spki="ab" * 32)).address is None
