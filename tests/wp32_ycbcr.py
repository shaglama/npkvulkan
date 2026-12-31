#!/usr/bin/env python3
"""WP-32 (AT-VK-25, without a device): the matrices for pictures of video are the exact ones of ITU-R BT.601, BT.709 and BT.2020, each number the nearest that floating point has, though they are made of
whole numbers alone. What they look like is a part of tests/wp23_context.py."""

from fractions import Fraction
from pathlib import Path
import random
import struct

from suite import Program
from vulkan import W, cmd

program = Program(Path(__file__).with_suffix(".npk"))
words = lambda data: struct.unpack(f"<{len(data) // 8}q", data)


def nearest(x: Fraction) -> int:
    """The bits of the number of 32 bits that is nearest, by looking at those around it"""
    if x == 0:
        return 0
    bits = struct.unpack("<I", struct.pack("<f", float(x)))[0]
    value = lambda b: Fraction(struct.unpack("<f", struct.pack("<I", b))[0])
    return min((bits - 1, bits, bits + 1), key=lambda b: (abs(value(b) - x), b & 1))


rng = random.Random(32)
pairs = [(1, 1), (1, 2), (1, 3), (-2, 3), (7, -9), (0, 5), (1 << 19, 1), ((1 << 24) - 1, 1 << 24), ((1 << 25) - 1, 1 << 25), ((1 << 25) + 1, 1 << 25), ((1 << 25) + 3, 1 << 25), ((1 << 25) + 5, 1 << 25), (999999999999, 1000000000000)]
pairs += [(rng.choice([-1, 1]) * rng.randrange(1, 1 << rng.randrange(1, 47)), rng.randrange(1, 1 << rng.randrange(1, 47))) for _ in range(20000)]
pairs = [(p, q) for p, q in pairs if p == 0 or 1 / 4096 < abs(p / q) < 1 << 19]
[(*_, data)] = program.batch([], [(1, b"".join(struct.pack("<2q", *p) for p in pairs))], both=True)
for (p, q), bits in zip(pairs, words(data), strict=True):
    assert bits == nearest(Fraction(p, q)), (p, q, hex(bits))

PARTS = [(Fraction(299, 1000), Fraction(114, 1000)), (Fraction(2126, 10000), Fraction(722, 10000)), (Fraction(2627, 10000), Fraction(593, 10000))]
keys = set()
for k, (*_, data) in enumerate(program.batch([], [(2, k, b"") for k in range(96)], both=True)):
    *rows, key = words(data)[:13]
    deep, full, x, y, linear, m = k & 1, k >> 1 & 1, k >> 2 & 1, k >> 3 & 1, k >> 4 & 1, k >> 5
    kr, kb = PARTS[m]
    kg = 1 - kr - kb
    read = Fraction(65535, 64) if deep else Fraction(255)           # codes for what is read as 1
    unit = 4 if deep else 1
    span = Fraction(1023 if deep else 255)
    y0, ys, cs = (0, span, span) if full else (16 * unit, 219 * unit, 224 * unit)
    luma, chroma = read / ys, read / cs
    dy, dc = Fraction(y0) / ys, Fraction(128 * unit) / cs
    of = [(0, 2 * (1 - kr)), (-2 * (1 - kb) * kb / kg, -2 * (1 - kr) * kr / kg), (2 * (1 - kb), 0)]
    want = [v for cb, cr in of for v in (luma, cb * chroma, cr * chroma, -dy - (cb + cr) * dc)]
    assert rows == [nearest(Fraction(v)) for v in want], (k, [float(v) for v in want])
    assert 1 <= key <= 192
    keys.add(key)
    model = {0: "YCBCR_601", 1: "YCBCR_709", 2: "YCBCR_2020"}[m]
    assert list(words(data)[13:]) == cmd("CREATE_YCBCR", 99, W["FORMAT_P010" if deep else "FORMAT_NV12"], W[model], full, x, y, linear)
assert len(keys) == 96
for size, (*_, data) in zip((2, 64, 1920, 1081), program.batch([], [(3, s, b"") for s in (2, 64, 1920, 1081)])):
    assert words(data) == (nearest(Fraction(1, 2 * size)), 0)
program.prove("proof_rows", domains="interval")
print(f"WP-32 PASS: {len(pairs)} quotients and the 1152 numbers of 96 kinds of pictures are the nearest there are")
