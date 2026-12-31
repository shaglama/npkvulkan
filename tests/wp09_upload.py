#!/usr/bin/env python3
"""WP-09, WP-10, WP-20 (AT-VK-10, AT-VK-18): the ring that uploads go through never gives away a byte that the GPU may still read, and the table of images no place that a frame may still look at; no place
in it is ever empty. Both are compared with plain lists."""

from pathlib import Path
import random
import struct

from suite import Program, spread
from vulkan import W, cmd

program = Program(Path(__file__).with_suffix(".npk"))
words = lambda data: struct.unpack(f"<{len(data) // 8}q", data)
packed = lambda steps: b"".join(struct.pack("<3q", *(*s, 0, 0)[:3]) for s in steps)


def ring(seed: int) -> tuple[int, int]:
    rng = random.Random(seed)
    size = rng.choice([256, 1000, 4096, 65536, 1 << 20, 3 << 20])
    steps, value, done = [], 0, 0
    for _ in range(rng.randrange(20, 400)):
        what = rng.random()
        if what < 0.6:
            steps.append((0, rng.choice([1, 13, 256, 4000, size // 3, size // 2, size, size + 1, -1, rng.randrange(1, size)]), rng.choice([1, 4, 8, 16, 64, 256, 256, 512, 0])))
        elif what < 0.75:
            value += 1
            steps.append((1, value))
        elif what < 0.9:
            done = max(done, value - rng.randrange(rng.choice([1, 4, 40])))
            steps.append((2, done))
        else:
            steps.append((3,))
    [(real, *_, data)] = program.batch([], [(1, size, packed(steps))], both=seed % 10 == 0)
    assert real == size // 256 * 256
    said = iter(words(data))
    taken, open_ones, given, refused, waits = [], [], 0, 0, []     # (begin, end, value)
    for step in steps:
        if step[0] == 0:
            at = next(said)
            _, bytes_, align = step
            if at < 0:
                refused += 1
                # Right for what can't be, and never while nothing is in use
                possible = 0 < bytes_ <= real and align in (1, 4, 8, 16, 64, 256)
                used = sum(e - b for b, e, _ in taken) + sum(e - b for b, e in open_ones)
                assert not possible or used > 0, (bytes_, align, used)
            else:
                given += 1
                assert at % align == 0 and at + bytes_ <= real
                for b, e in [(b, e) for b, e, _ in taken] + open_ones:
                    assert at + bytes_ <= b or e <= at, "somebody still has this"
                open_ones.append((at, at + bytes_))
        elif step[0] == 1:
            if open_ones:
                waits = waits[:15] if len(waits) == 16 else waits
                waits.append(step[1])
                taken += [(b, e, step[1]) for b, e in open_ones]
            open_ones = []
        elif step[0] == 2:
            waits = [w for w in waits if w > step[1]]
            taken = [t for t in taken if t[2] > step[1]]
        else:
            room, first = next(said), next(said)
            assert 0 <= room <= real and (first in waits[:1] if waits else first == 0), (first, waits)
    assert next(said, None) is None
    return given, refused


results = spread(ring, list(range(800)))
given, refused = (sum(r[i] for r in results) for i in (0, 1))
# What ring_room says can always be taken
for size in 1024, 4096, 1 << 16:
    steps = [(0, 700, 1), (1, 1), (0, 100, 4), (2, 1), (3,)]
    [(*_, data)] = program.batch([], [(1, size, packed(steps))])
    room = words(data)[2]
    [(*_, data)] = program.batch([], [(1, size, packed([*steps, (0, room, 256)]))])
    assert words(data)[-1] >= 0 or room == 0

# --- The table
NOTHING = 99


def table(seed: int) -> int:
    rng = random.Random(5000 + seed)
    room = rng.choice([1, 5, 64, 4096])
    steps, model, free_after, frame, done, next_image = [], {}, {}, 0, 0, 1000
    for _ in range(400):
        what = rng.random()
        if what < 0.45:
            next_image += 1
            steps.append((0, next_image))
        elif what < 0.7:
            steps.append((1, rng.randrange(-1, min(room, 200) + 1), frame))
        elif what < 0.85:
            frame += 1
            done = max(done, frame - rng.randrange(4))
            steps.append((2, done))
        else:
            steps.append((3, rng.randrange(-1, room + 1)))
    [(*_, data)] = program.batch([], [(2, room, packed(steps))], both=seed % 10 == 0)
    w, at = words(data), 0

    def commands() -> list[tuple]:
        nonlocal at
        n = w[at]
        chunk, at = w[at + 1:at + 1 + n], at + 1 + n
        assert n % 4 == 0 and all(chunk[i] == cmd("TABLE_IMAGE", 0, 0, 0)[0] for i in range(0, n, 4))
        return [chunk[i + 1:i + 4] for i in range(0, n, 4)]

    shown = {}
    assert commands() == [(0, NOTHING, room)]
    model, leaving = {}, []
    for step in steps:
        answer, at = w[at], at + 1
        for place, image, count in commands():
            assert count == 1
            # What was there can't be looked at any more, or the place is a new one
            assert place not in model or image == NOTHING
            shown[place] = image
        if step[0] == 0:
            if answer < 0:
                assert len(model) + len(leaving) == room
            else:
                assert answer not in model and answer not in [p for p, _ in leaving] and answer < room and shown[answer] == step[1]
                model[answer] = step[1]
        elif step[0] == 1:
            assert answer == (step[1] in model)
            if answer:
                del model[step[1]]
                leaving.append((step[1], step[2]))
        elif step[0] == 2:
            for p, after in leaving:
                assert (shown[p] == NOTHING) == (after <= step[1]), (p, after, step)
            leaving = [(p, after) for p, after in leaving if after > step[1]]
        else:
            assert answer == model.get(step[1], 0)
    assert at == len(w)
    return sum(s[0] == 0 for s in steps)


added = sum(spread(table, list(range(300))))

# --- Bands of rows, and which way pixels go
rng = random.Random(3)
asked = [(rng.choice([0, 1, 100, 4096, 16384]), rng.choice([0, 1, 7, 4096]), rng.choice([0, 99, 100, 4096, 1 << 20, 1 << 25])) for _ in range(500)]
[(*_, data)] = program.batch([], [(3, packed(asked))], both=True)
for (row, rows, room), (n, by_cpu) in zip(asked, zip(*[iter(words(data))] * 2), strict=True):
    assert n == (min(rows, room // row) if row and rows else 0) and by_cpu == (row & 3 == 1 and rows & W["IMAGE_HOST_COPY"] != 0)
[(*_, data)] = program.batch([], [(3, packed([(1, W["IMAGE_HOST_COPY"] | 4, 0), (3, W["IMAGE_HOST_COPY"], 0), (0, W["IMAGE_HOST_COPY"], 0), (1, 4, 0)]))])
assert words(data)[1::2] == (1, 0, 0, 0)

# --- Layouts, and what is pushed
bindings = [(0, 2, 1), (5, 3, 16), (31, 5, 17), (5, 2, 1), (32, 2, 1), (-1, 2, 1), (6, 7, 1), (6, 0, 1), (6, 1, 0)]
good = [(0, 2), (5, 3), (31, 5)]
for pushed, fits in [(good, 1), (good[::-1], 1), (good[:2], 0), ([*good[:2], good[1]], 0), ([*good[:2], (31, 4)], 0), ([*good[:2], (30, 5)], 0), ([*good[:2], (40, 5)], 0), ([*good, (1, 2)], 0)]:
    data = packed(bindings) + b"".join(struct.pack("<2q", *p) for p in pushed)
    [(*_, data)] = program.batch([], [(4, len(bindings), data)], both=True)
    w = words(data)
    assert w[:10] == (1, 1, 1, 0, 0, 0, 0, 0, 0, fits), (pushed, w[:10])
    assert list(w[11:]) == cmd("CREATE_LAYOUT", 55, 16, W["IN_VERTEX"], 1, 3, 7, 2 | 1 << 32, 3 | 5 << 16 | 16 << 32, 5 | 31 << 16 | 17 << 32), w

program.prove("proof_ring", domains="interval")
print(f"WP-09 PASS: {given} pieces of rings of any size are free when they are given ({refused} that don't fit are not); of {added} images that go into tables none takes a place that a frame can still look at")
