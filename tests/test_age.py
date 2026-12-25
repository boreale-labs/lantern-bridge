# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The sealed files: what the `age` tool wrote is read, and what is changed, cut or for another key is refused."""

from __future__ import annotations

import base64
import io
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from lantern_bridge import age

#: A key for the tests only: the bytes 0 to 31.
KEY = age._bech32(age._PRIVATE, bytes(range(32))).upper()
#: `age -r <its public key>` (v1.2.1), of the line below.
BY_THE_TOOL = (
    "YWdlLWVuY3J5cHRpb24ub3JnL3YxCi0+IFgyNTUxOSBVQU5DRGNNcXRSSC9RVjBrdEhid3NJOE5pazVZQ0xoUC9JOGFNMC9DUEFn"
    "CjJhTnRRcy9pWkxnQUg1WTFUbHp4cEZBTTQxQVVhR3orSlprMEw3RnpaeXMKLS0tIFVXREFxOVEzYjEwUzRBRTBsdWo2bVJIdGtQ"
    "a1BtT2N6Q3lzM05BaTYvWVkKgO+6OGXHj5yjBtJ9TpNvcNFq2FChjtikqqMSBLAJ5eCnOJZ2nxD3sAtlV+ZxMe0rs+9Oavr8GqM="
)
LINE = b"written by the age tool\n"


def _sealed(data: bytes, public: str | None = None) -> bytes:
    out = io.BytesIO()
    sealing = age.Sealing(out, public or age.public_of(KEY))
    for at in range(0, len(data), 50_000):
        sealing.write(data[at : at + 50_000])
    sealing.finish()
    return out.getvalue()


def test_what_the_age_tool_wrote_is_read() -> None:
    assert age.Opened(io.BytesIO(base64.b64decode(BY_THE_TOOL)), KEY).read() == LINE


@pytest.mark.skipif(shutil.which("age") is None, reason="the age tool is not installed")
def test_the_age_tool_reads_what_is_written_here(tmp_path: Path) -> None:
    (tmp_path / "key").write_text(KEY)
    data = os.urandom(2 * age.CHUNK + 5)
    (tmp_path / "sealed").write_bytes(_sealed(data))
    said = subprocess.run(["age", "-d", "-i", tmp_path / "key", tmp_path / "sealed"], capture_output=True, check=True)
    assert said.stdout == data


@pytest.mark.parametrize("size", [0, 1, age.CHUNK - 1, age.CHUNK, age.CHUNK + 1, 3 * age.CHUNK])
def test_a_file_of_any_size_comes_back_whole_and_from_anywhere(size: int) -> None:
    data = os.urandom(size)
    opened = age.Opened(io.BytesIO(_sealed(data)), KEY)
    assert opened.size == size and opened.read() == data
    opened.seek(size // 2)
    assert opened.read(10) == data[size // 2 : size // 2 + 10]
    opened.check()


def test_a_change_a_cut_or_another_key_is_refused() -> None:
    data = os.urandom(3 * age.CHUNK)
    sealed = _sealed(data)
    with pytest.raises(age.WrongKey):
        age.Opened(io.BytesIO(sealed), age.new_key())
    with pytest.raises(age.WrongKey):
        age.Opened(io.BytesIO(sealed))
    whole = age.CHUNK + 16
    for cut in (1, 16, whole, 2 * whole, len(sealed) - 40, len(sealed)):  # between two chunks too
        with pytest.raises(age.AgeError):
            age.Opened(io.BytesIO(sealed[:-cut]), KEY)
    for at in (30, 100, 170, len(sealed) - 1):
        changed = bytearray(sealed)
        changed[at] ^= 1
        with pytest.raises(age.AgeError):
            age.Opened(io.BytesIO(bytes(changed)), KEY)
    changed = bytearray(sealed)
    changed[-(2 * whole + 10)] ^= 1  # in the middle: seen when it is read
    with pytest.raises(age.AgeError, match="damaged"):
        age.Opened(io.BytesIO(bytes(changed)), KEY).check()


def test_a_file_that_was_not_finished_is_refused() -> None:
    out = io.BytesIO()
    age.Sealing(out, age.public_of(KEY)).write(b"x" * 200_000)
    with pytest.raises(age.AgeError):
        age.Opened(out, KEY) if out.seek(0) == 0 else None


def test_the_file_key_opens_its_own_file_only() -> None:
    out = io.BytesIO()
    sealing = age.Sealing(out, age.public_of(KEY))
    sealing.write(b"one")
    sealing.finish()
    out.seek(0)
    assert age.Opened(out, file_key=sealing.file_key).read() == b"one"
    with pytest.raises(age.AgeError):
        age.Opened(io.BytesIO(_sealed(b"other")), file_key=sealing.file_key)


def test_a_key_is_read_as_people_type_it_and_a_wrong_letter_is_seen() -> None:
    assert age.private_in(f"# my copies\n# public key: {age.public_of(KEY)}\n{KEY.lower()}\n") == KEY
    assert age.private_in(f"  {KEY[:40]} {KEY[40:]} ") == KEY
    public = age.public_of(KEY)
    assert age.checked_public(f" {public.upper()} ") == public
    wrong = KEY[:-1] + ("Q" if KEY[-1] != "Q" else "P")
    for text in ("", "secret", wrong, public, KEY[:-8], KEY + "Q", KEY[:30] + KEY[30:].lower()):
        with pytest.raises(age.AgeError):
            age.private_in(text)
    with pytest.raises(age.AgeError):
        age.checked_public(KEY)
