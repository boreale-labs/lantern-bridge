# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A QR code (ISO/IEC 18004) as the path of an SVG, without a package: the link of an invitation, for a phone.

Byte mode, error correction level M, versions 1 to 10 (213 bytes at most), the mask of the lowest penalty. The same
drawing as the specification's ``tools/qr.py``, whose tables were checked against the standard's.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

#: Level M, per version: error correction codewords per block, then (blocks, data codewords per block) groups.
_BLOCKS: dict[int, tuple[int, tuple[tuple[int, int], ...]]] = {
    1: (10, ((1, 16),)),
    2: (16, ((1, 28),)),
    3: (26, ((1, 44),)),
    4: (18, ((2, 32),)),
    5: (24, ((2, 43),)),
    6: (16, ((4, 27),)),
    7: (18, ((4, 31),)),
    8: (22, ((2, 38), (2, 39))),
    9: (22, ((3, 36), (2, 37))),
    10: (26, ((4, 43), (1, 44))),
}
_ALIGNMENT: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}
_MASKS: tuple[Callable[[int, int], bool], ...] = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)
#: The empty modules a reader needs around the code.
_QUIET = 4


@dataclass(frozen=True, slots=True)
class Code:
    """A code to draw: the side of its square, the quiet zone included, and the path of its dark modules."""

    size: int
    path: str


def _tables() -> tuple[list[int], list[int]]:
    exp, log, x = [0] * 512, [0] * 256, 1
    for i in range(255):
        exp[i], log[x] = x, i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_EXP, _LOG = _tables()


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _remainder(data: list[int], count: int) -> list[int]:
    """The Reed-Solomon codewords of `data`, over GF(256) (x^8+x^4+x^3+x^2+1)."""
    generator = [1]
    for i in range(count):
        generator = [
            (generator[j] if j < len(generator) else 0) ^ _mul(generator[j - 1] if j else 0, _EXP[i])
            for j in range(len(generator) + 1)
        ]
    result = [0] * count
    for byte in data:
        factor = byte ^ result[0]
        result = [*result[1:], 0]
        for j in range(count):
            result[j] ^= _mul(generator[j + 1], factor)
    return result


def _capacity(version: int) -> int:
    return sum(n * k for n, k in _BLOCKS[version][1])


def _bits(value: int, length: int) -> list[int]:
    return [(value >> (length - 1 - i)) & 1 for i in range(length)]


def _codewords(data: bytes, version: int) -> list[int]:
    """The data, padded, cut into blocks, each with its error correction, interleaved."""
    total = _capacity(version)
    bits = _bits(0b0100, 4) + _bits(len(data), 8 if version < 10 else 16)
    for byte in data:
        bits += _bits(byte, 8)
    bits += [0] * min(4, total * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(total - len(words))]
    ec, groups = _BLOCKS[version]
    blocks: list[list[int]] = []
    at = 0
    for n, k in groups:
        for _ in range(n):
            blocks.append(words[at : at + k])
            at += k
    checks = [_remainder(block, ec) for block in blocks]
    out = [block[i] for i in range(max(map(len, blocks))) for block in blocks if i < len(block)]
    return out + [check[i] for i in range(ec) for check in checks]


def _format_bits(mask: int) -> int:
    value = mask << 10  # level M is 00
    for i in range(14, 9, -1):
        if value >> i & 1:
            value ^= 0x537 << (i - 10)
    return ((mask << 10) | value) ^ 0x5412


def _version_bits(version: int) -> int:
    value = version << 12
    for i in range(17, 11, -1):
        if value >> i & 1:
            value ^= 0x1F25 << (i - 12)
    return (version << 12) | value


def _penalty(m: list[list[bool]]) -> int:
    n, score = len(m), 0
    for grid in (m, [list(column) for column in zip(*m, strict=True)]):
        for row in grid:
            run = 1
            for i in range(1, n):
                if row[i] == row[i - 1]:
                    run += 1
                    score += 3 if run == 5 else 1 if run > 5 else 0
                else:
                    run = 1
            line = "".join("1" if dark else "0" for dark in row)
            score += 40 * (line.count("10111010000") + line.count("00001011101"))
    for r in range(n - 1):
        for c in range(n - 1):
            if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                score += 3
    dark = sum(map(sum, m)) * 100 // (n * n)
    return score + 10 * (abs(dark - 50) // 5)


def modules(text: str) -> list[list[bool]]:
    """The code of `text` as rows, True for a dark module; ValueError when it does not fit version 10."""
    data = text.encode("utf-8")
    version = next((v for v in _BLOCKS if len(data) + (2 if v < 10 else 3) <= _capacity(v)), None)
    if version is None:
        raise ValueError(f"{len(data)} bytes do not fit a QR code of version 10")
    n = 17 + 4 * version
    cell = [[False] * n for _ in range(n)]
    fixed = [[False] * n for _ in range(n)]

    def put(r: int, c: int, dark: bool) -> None:
        cell[r][c], fixed[r][c] = dark, True

    for r, c in ((0, 0), (0, n - 7), (n - 7, 0)):  # the finder patterns, with their separators
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                if 0 <= r + dr < n and 0 <= c + dc < n:
                    ring = max(abs(dr - 3), abs(dc - 3))
                    put(r + dr, c + dc, ring <= 3 and ring != 2)
    for r in _ALIGNMENT[version]:
        for c in _ALIGNMENT[version]:
            if not fixed[r][c]:  # not on a finder pattern
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        put(r + dr, c + dc, max(abs(dr), abs(dc)) != 1)
    for i in range(8, n - 8):  # the timing patterns
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    put(n - 8, 8, True)
    for i in range(9):  # where the format goes, once the mask is chosen
        fixed[8][i] = fixed[i][8] = True
    for i in range(8):
        fixed[8][n - 1 - i] = fixed[n - 1 - i][8] = True
    if version >= 7:
        for i in range(18):
            fixed[i // 3][n - 11 + i % 3] = fixed[n - 11 + i % 3][i // 3] = True
    bits = [bit for word in _codewords(data, version) for bit in _bits(word, 8)]
    at, up, c = 0, True, n - 1
    while c > 0:
        if c == 6:
            c -= 1
        for r in range(n - 1, -1, -1) if up else range(n):
            for cc in (c, c - 1):
                if not fixed[r][cc]:
                    cell[r][cc] = at < len(bits) and bool(bits[at])  # the last few modules stay light
                    at += 1
        up, c = not up, c - 2

    def masked(mask: int) -> list[list[bool]]:
        flip = _MASKS[mask]
        m = [[dark != (not fixed[r][c] and flip(r, c)) for c, dark in enumerate(row)] for r, row in enumerate(cell)]
        told = _format_bits(mask)
        for i in range(15):
            dark = bool(told >> i & 1)
            m[i if i < 6 else i + 1 if i < 8 else n - 15 + i][8] = dark
            m[8][n - 1 - i if i < 8 else 15 - i if i < 9 else 14 - i] = dark
        if version >= 7:
            told = _version_bits(version)
            for i in range(18):
                m[i // 3][n - 11 + i % 3] = m[n - 11 + i % 3][i // 3] = bool(told >> i & 1)
        return m

    return min((masked(mask) for mask in range(8)), key=_penalty)


def draw(text: str) -> Code | None:
    """The code of `text`, or None when it is too long for one."""
    try:
        rows = modules(text)
    except ValueError:
        return None
    path = ""
    for r, row in enumerate(rows):
        start = None
        for c, dark in enumerate([*row, False]):
            if dark and start is None:
                start = c
            elif not dark and start is not None:
                path += f"M{start + _QUIET} {r + _QUIET}h{c - start}v1h-{c - start}z"
                start = None
    return Code(len(rows) + 2 * _QUIET, path)
