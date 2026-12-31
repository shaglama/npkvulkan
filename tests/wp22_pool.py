#!/usr/bin/env python3
"""WP-22 (AT-VK-21, without a driver): which image of a pool a frame gets. Never one that somebody else has, never one of an old size, and at most four of the present one; how old its pixels are; and an
image of an old size goes once, when it is nobody's. Also which layouts of an image can be true."""

from pathlib import Path
import random
import struct

from suite import Program, spread
from vulkan import W

program = Program(Path(__file__).with_suffix(".npk"))
words = lambda data: struct.unpack(f"<{len(data) // 8}q", data)


def pool(seed: int) -> tuple[int, int]:
    rng = random.Random(seed)
    steps = []
    for _ in range(400):
        steps += rng.choice([[(0, 0), (1, 0)], [(0, 0), (1, 0), (2, -1)], [(0, 0), (1, 0), (2, -1)], [(0, 0)], [(3, rng.randrange(-1, 9))], [(3, rng.randrange(8))], [(2, rng.randrange(-1, 9))], [(4, 0)]] +
                            [[(3, rng.randrange(8))]] * rng.randrange(3))
    # What a frame gets is only known when it is there: so the steps that need it are written with the model
    images, frames, taken, made, waits, none = {}, 0, -1, 0, [], 0       # number -> old, busy, last frame, name
    asked = []
    for what, n in steps:
        if what == 0:
            current = {i: m for i, m in images.items() if not m[0]}
            free = [i for i, m in current.items() if not m[1]]
            if free:
                best = max(current[i][2] for i in free)
                i = max(i for i in free if current[i][2] == best)
            elif len(current) < 4 and len(images) < 8:
                i = min(set(range(8)) - set(images))
                made += 1
                images[i] = [False, False, 0, made]
            else:
                i, none = -1, none + 1
            m = images.get(i)
            waits.append((i, frames + 1 - m[2] if m and m[2] else 0, m[3] if m else 0))
            taken = i
        elif what == 1:
            if taken >= 0:
                frames += 1
                images[taken][2] = frames
            last, taken = taken, -1
            waits.append((-1,))
        elif what == 2:
            n = last if n == -1 and asked and asked[-1][0] == 1 else n
            waits.append((int(n in images),))
            if n in images:
                images[n][1] = True
        elif what == 3:
            waits.append(((1 + 2 * images[n][0]) if n in images else 0,))
            if n in images:
                images[n][1] = False
                if images[n][0]:
                    del images[n]
        else:
            gone = [i for i, m in images.items() if not m[1]]
            waits.append((sum(1 << i for i in gone),))
            images = {i: [True, *m[1:]] for i, m in images.items() if m[1]}
            taken = -1
        asked.append((what, n))
    data = b"".join(struct.pack("<2q", *s) for s in asked)
    [(*_, out)] = program.batch([], [(0, data)], both=seed % 10 == 0)
    assert words(out) == tuple(v for w in waits for v in w), seed
    return made, none


results = spread(pool, list(range(600)))
made, none = (sum(r[i] for r in results) for i in (0, 1))
assert none > 100

good = [0, 100, 50, 1, 0, 0, 0, 0, 400, 0, 0, 0, 20000]
layouts = [(good, 1), ([77, *good[1:]], 1), ([5, *good[1:]], 0)]
for at, v, fine in [(1, 0, 0), (1, 101, 0), (1, 65536, 0), (2, 0, 0), (2, 51, 0), (3, 0, 0), (3, 5, 0), (3, 2, 0), (4, 1, 0), (4, -1, 0), (8, 399, 0), (8, 401, 0), (8, 0, 0), (12, 19999, 0), (12, 20001, 1), (12, 0, 0), (12, -1, 0),
                    (8, 1 << 62, 0), (4, 1 << 62, 0)]:
    layouts.append(([*good[:at], v, *good[at + 1:]], fine))
two = [77, 100, 50, 2, 0, 16384, 0, 0, 512, 64, 0, 0, 20000]
layouts += [(two, 1), ([*two[:5], 20000, *two[6:]], 0), ([*two[:9], 0, *two[10:]], 0), ([*two[:8], 4194305, *two[9:]], 0)]
[(*_, out)] = program.batch([], [(1, b"".join(struct.pack("<13q", *v) for v, _ in layouts))], both=True)
assert words(out) == tuple(fine for _, fine in layouts), [v for (v, fine), said in zip(layouts, words(out)) if fine != said]
program.prove("proof_file", domains="interval")
print(f"WP-22 PASS: {made} images of 600 pools go to one user at a time and are gone when they should be; {none} times there was none; {len(layouts)} layouts are judged right")
