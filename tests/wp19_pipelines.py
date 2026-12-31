#!/usr/bin/env python3
"""WP-19 (AT-VK-17): pipelines go to the driver as they were described, and only when they make sense; and a file with what the device has compiled is taken only when every byte of it is as it was
written, on the same device."""

import os
from pathlib import Path
import random
import struct
import tempfile

from suite import Program
from vulkan import W, cmd

program = Program(Path(__file__).with_suffix(".npk"))
words = lambda data: struct.unpack(f"<{len(data) // 8}q", data)
folder = Path(tempfile.mkdtemp(dir=program.folder))
run = lambda cases, **more: program.batch([str(folder)], cases, **more)
M = 2**64

# --- XXH64, as its author describes it
P = 11400714785074694791, 14029467366897019727, 1609587929392839161, 9650029242287828579, 2870177450012600261
rotl = lambda v, n: (v << n | v >> 64 - n) % M
mix = lambda acc, v: rotl((acc + v * P[1]) % M, 31) * P[0] % M


def xxh64(data: bytes, seed: int = 0) -> int:
    n, at = len(data), 0
    if n >= 32:
        v = [(seed + P[0] + P[1]) % M, (seed + P[1]) % M, seed, (seed - P[0]) % M]
        while at + 32 <= n:
            v = [mix(x, y) for x, y in zip(v, struct.unpack_from("<4Q", data, at))]
            at += 32
        h = sum(rotl(x, r) for x, r in zip(v, (1, 7, 12, 18))) % M
        for x in v:
            h = ((h ^ mix(0, x)) * P[0] + P[3]) % M
    else:
        h = (seed + P[4]) % M
    h = (h + n) % M
    while at + 8 <= n:
        h = (rotl(h ^ mix(0, struct.unpack_from("<Q", data, at)[0]), 27) * P[0] + P[3]) % M
        at += 8
    if at + 4 <= n:
        h = (rotl(h ^ struct.unpack_from("<I", data, at)[0] * P[0] % M, 23) * P[1] + P[2]) % M
        at += 4
    for byte in data[at:]:
        h = rotl(h ^ byte * P[4] % M, 11) * P[0] % M
    h = (h ^ h >> 33) * P[1] % M
    h = (h ^ h >> 29) * P[2] % M
    return h ^ h >> 32


assert xxh64(b"") == 0xEF46DB3751D8E999 and xxh64(b"abc") == 0x44BC2CF5AD770999     # as published
rng = random.Random(19)
texts = [b"", b"abc", *(rng.randbytes(n) for n in [*range(1, 80), 100, 255, 1000, 4096, 65537])]
for text, (h, *_) in zip(texts, run([(1, 0, t) for t in texts], both=True)):
    assert h % M == xxh64(text), len(text)
[(h, *_)] = run([(1, 12345, b"x" * 77)])
assert h % M == xxh64(b"x" * 77, 12345)

# --- The file
head = struct.pack("<4I", 32, 1, 4318, 9000) + bytes([*range(1, 16), 255])
data = head + rng.randbytes(500)
[(ours, at, *_, file)] = run([(2, 2, data)], both=True)
assert ours == 1 and at == 24 and file == b"npkvk\0\1\0" + struct.pack("<2Q", len(data), xxh64(data)) + data
bad = [b"", file[:-1], file + b"\0", file[:23], file[24:]]
for i in [*range(56), *(rng.randrange(56, len(file)) for _ in range(100))]:
    bad.append(file[:i] + bytes([file[i] ^ 1 << rng.randrange(8)]) + file[i + 1:])
for other in struct.pack("<4I", 32, 1, 4319, 9000) + head[16:], struct.pack("<4I", 32, 1, 4318, 9001) + head[16:], struct.pack("<4I", 32, 2, 4318, 9000) + head[16:], struct.pack("<4I", 33, 1, 4318, 9000) + head[16:], \
        head[:31] + b"\0", head[:20]:
    other += data[32:] if len(other) == 32 else b""
    bad.append(b"npkvk\0\1\0" + struct.pack("<2Q", len(other), xxh64(other)) + other)
assert [at for at, *_ in run([(2, 1, f) for f in [file, *bad]], both=True)] == [24] + [-1] * len(bad)
assert run([(2, 2, head[:31])])[0][:2] == (0, -1)

name = folder / f"npkvulkan/4318-9000-{head[16:].hex()}.bin"
assert run([(5, b"")], both=True)[0][4] == b"" and not list(folder.iterdir())
for level in "O0", "O2":
    fresh = Path(tempfile.mkdtemp(dir=program.folder)) / "cache"
    with tempfile.NamedTemporaryFile() as cases:
        cases.write(struct.pack("<7q", len(data), 4, 0, 0, 0, 0, 0) + data)
        cases.flush()
        out = program.run(fresh, cases.name, level=level)
    assert struct.unpack_from("<2q", out) == (len(data), 1) and out[40:] == data
    [one] = (fresh / "npkvulkan").iterdir()
    assert one.name == name.name and one.read_bytes() == file and fresh.stat().st_mode & 0o777 == 0o700
assert run([(4, data)])[0][4] == data
more = head + rng.randbytes(9000)
assert run([(4, more), (5, b"")])[1][4] == more and [p.name for p in name.parent.iterdir()] == [name.name]
name.write_bytes(bad[7])
assert run([(5, b"")])[0][4] == b""
assert run([(4, head[:20])])[0][0] == 0                     # that is no cache
if os.getuid():                                             # nothing can be written there: no more than a slower start
    name.parent.chmod(0o500)
    assert run([(4, data)])[0][0] == 0 and [p.name for p in name.parent.iterdir()] == [name.name]
    name.parent.chmod(0o700)

# --- Pipelines
BGRA, D32 = W["FORMAT_B8G8R8A8_UNORM"], W["FORMAT_D32_SFLOAT"]
RIGHT = dict(layout=7, vertex=0, fragment=1, blend=1, colors=1, color=[BGRA, 0, 0, 0], depth=0, compare=0, flags=1, buffers=[], attributes=[])


def numbers(**changes) -> bytes:
    p = RIGHT | changes
    buffers = [v for b in p["buffers"] for v in b][:16]
    attributes = [v for a in p["attributes"] for v in a]
    count = p.get("counts", (len(p["buffers"]), len(p["attributes"])))
    return struct.pack("<46q", p["layout"], p["vertex"], p["fragment"], p["blend"], p["colors"], *p["color"], p["depth"], p["compare"], p["flags"], *count, *buffers, *[0] * (16 - len(buffers)), *attributes,
                       *[0] * (16 - len(attributes)))


vertices = dict(buffers=[(24, 0), (8, 1)], attributes=[(0, 0, W["FORMAT_R32G32_SFLOAT"], 0), (3, 1, BGRA, 4)])
good = [{}, dict(depth=D32, compare=2, flags=3), dict(colors=0, color=[0] * 4, depth=D32), dict(colors=4, color=[BGRA] * 4), dict(blend=2, fragment=3), dict(flags=9), vertices]
for changes, (fault, compute, vertex, fragment, data) in zip(good, run([(3, numbers(**g)) for g in good], both=True)):
    p = RIGHT | changes
    want = cmd("CREATE_GRAPHICS", 1000, 7, 2000, 4 * vertex, 3000, 4 * fragment, p["flags"], p["blend"], p["compare"], p["depth"], p["colors"], *p["color"], len(p["buffers"]), len(p["attributes"]), 4000,
               *(v for b in p["buffers"] for v in b), *(v for a in p["attributes"] for v in a))
    assert fault == 0 and list(words(data)) == want and compute == 1, (changes, fault)
SHADER, STATE, NOT_HERE, NO_SCALAR = 1, 2, 3, 4
wrong = [(SHADER, dict(vertex=1)), (SHADER, dict(fragment=0)), (SHADER, dict(fragment=4)), (STATE, dict(layout=0)), (STATE, dict(colors=5)), (STATE, dict(colors=-1)), (STATE, dict(blend=5)), (STATE, dict(blend=-1)),
         (STATE, dict(compare=1)), (STATE, dict(compare=3, depth=D32)), (STATE, dict(flags=16)), (STATE, dict(flags=2)), (STATE, dict(depth=BGRA)), (STATE, dict(color=[D32, 0, 0, 0])), (STATE, dict(color=[0, 0, 0, 0])),
         (STATE, dict(colors=0)), (STATE, dict(blend=2, colors=2, color=[BGRA, BGRA, 0, 0])), (STATE, dict(counts=(9, 0))), (STATE, dict(counts=(0, 17))), (STATE, vertices | dict(buffers=[(2049, 0), (8, 1)])),
         *((STATE, vertices | dict(attributes=[a])) for a in [(16, 0, BGRA, 0), (0, 2, BGRA, 0), (0, 0, D32, 0), (0, 0, 7777, 0), (0, 0, BGRA, 2048), (0, -1, BGRA, 0)]),
         (STATE, vertices | dict(attributes=[(1, 0, BGRA, 0), (1, 1, BGRA, 0)]))]
for (fault, changes), (said, *_, data) in zip(wrong, run([(3, numbers(**g)) for _, g in wrong], both=True)):
    assert said == fault and not data, (changes, said, fault)
for case, fault in [((3, 1, 0, 0), NO_SCALAR), ((3, 0, 0, 1), 0), ((3, 0, 0, 0, 1), 0)]:
    assert run([(*case, numbers())])[0][0] == fault
assert run([(3, 0, 0, 1, numbers(blend=2, fragment=3))])[0][0] == NOT_HERE and run([(3, 0, 0, 0, 1, numbers(flags=9))])[0][0] == NOT_HERE
assert run([(3, numbers(fragment=4))])[0][1] == 0           # as a pipeline that computes that one is right

print(f"WP-19 PASS: a pipeline cache goes to a file and back, and {len(bad) + 1} files that are not whole or of another device are not taken; {len(good)} pipelines are on the wire as they were described, "
      f"and {len(wrong) + 3} that make no sense are not")
