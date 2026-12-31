#!/usr/bin/env python3
"""WP-08, WP-10 (AT-VK-08 to 10): places in GPU memory. 100,000 of them are taken and given back at random; no two ever have a byte in common, all begin where they have to, and at the end the piece is
whole again. Buffers and images never share a page, and what is flushed is made of whole atoms within the piece."""

from pathlib import Path
import random
import struct

from suite import Program, spread

program = Program(Path(__file__).with_suffix(".npk"))
UNIT = 128
MIB = 1 << 20


def words(data: bytes) -> tuple[int, ...]:
    return struct.unpack(f"<{len(data) // 8}q", data)


# --- One piece
def torture(seed: int) -> tuple[int, int, int]:
    """Up to 12,500 steps on one piece, which end with everything given back"""
    rng = random.Random(seed)
    size = rng.choice((16 * MIB, 64 * MIB, 4096, 1000000, 128, 5 * MIB + 77))
    steps, live, count = [], [], 0
    small = rng.random() < 0.5
    for _ in range(rng.choice((500, 12500))):
        if live and rng.random() < (0.45 if len(live) < 400 else 0.6):
            steps.append((-1 - live.pop(rng.randrange(len(live))), 0))
        else:
            want = rng.choice((1, 100, 128, 129, 4096, 65536, rng.randrange(1, 5000), rng.randrange(1, size // 8 + 2) if not small else rng.randrange(1, 3000)))
            steps.append((want, 1 << rng.choice((0, 2, 4, 7, 8, 12, 16, 17))))
            live.append(count)
            count += 1
    rng.shuffle(live)
    steps += [(-1 - i, 0) for i in live]
    [(taken, whole, _, _, data)] = program.batch([], [(1, size, b"".join(struct.pack("<2q", *s) for s in steps))], both=seed % 4 == 0)
    answers, places, held, refused = words(data), [], {}, 0
    total = size // UNIT * UNIT
    marks = bytearray(total // UNIT)            # by whom a unit is held, as a flag
    for (want, align), said in zip(steps, answers, strict=True):
        if want < 0:
            at, n = places[-1 - want]
            assert said == int(at >= 0), (seed, want, said)         # a refused place can't be given back
            if at >= 0:
                marks[at // UNIT:at // UNIT + n] = bytes(n)
        else:
            n = -(-want // UNIT)
            places.append((said, n))
            if said < 0:
                refused += 1
                # Only when there is none that is as large as the next bin says
                longest = max((len(run) for run in bytes(marks).split(b"\1")), default=0) * UNIT
                need = n * UNIT + max(align - UNIT, 0)
                assert longest < need * 17 / 16 + UNIT or want > total, (seed, want, align, longest)
            else:
                assert said % align == 0 and said % UNIT == 0 and said + want <= total, (seed, want, align, said)
                assert not any(marks[said // UNIT:said // UNIT + n]), (seed, "two have the same bytes")
                marks[said // UNIT:said // UNIT + n] = b"\1" * n
    assert not any(marks) and taken == 0 and whole == total, (seed, taken, whole)
    return len(steps), refused, seed


results = spread(torture, list(range(40)))
steps, refused = sum(r[0] for r in results), sum(r[1] for r in results)
assert steps > 150000 and refused > 100
# What makes no sense is refused, and so is giving something back twice
odd = [(0, 1), (-1, 0), (5000, 1), (100, 3), (100, 0), (100, 1 << 60), (4096, 1), (-6, 0), (-6, 0)]
[(taken, whole, _, _, data)] = program.batch([], [(1, 4096, b"".join(struct.pack("<2q", *s) for s in odd))], both=True)
assert words(data) == (-1, 0, -1, -1, -1, -1, 0, 1, 0) and (taken, whole) == (0, 4096), words(data)


# --- All pieces
def pieces(seed: int) -> int:
    rng = random.Random(1000 + seed)
    slab = rng.choice((16, 64)) * MIB
    steps, live, count, page = [], [], 0, rng.choice((4096, 131072))
    for _ in range(3000):
        if live and rng.random() < 0.45:
            steps.append((-1 - live.pop(rng.randrange(len(live))), 0, 0, 0, 0))
        else:
            size = rng.choice((256, 65536, rng.randrange(1, MIB), rng.randrange(1, slab * 2) if rng.random() < 0.05 else 1000))
            steps.append((size, 1 << rng.choice((4, 8, 12, 16)), rng.randrange(3), rng.randrange(2), int(rng.random() < 0.02)))
            live.append(count)
            count += 1
    steps += [(-1 - i, 0, 0, 0, 0) for i in live]
    [(made, *_, data)] = program.batch([], [(5, slab, b"".join(struct.pack("<5q", *s) for s in steps))])
    answers = words(data)
    held, seen, kinds = {}, [], {}
    for (size, align, kind, image, own), (memory, offset, whole) in zip(steps, zip(*[iter(answers)] * 3), strict=True):
        if size < 0:
            mem, at, n, alone = seen[-1 - size]
            assert memory == (mem if alone else 0), (seed, memory, mem)
            held[mem].remove((at, n))
            continue
        assert memory > 0 and offset % align == 0 and offset + size <= whole, (seed, size, memory)
        # A piece is of one type and for one class, so that nothing linear and nothing optimal are ever within one page of any size
        assert kinds.setdefault(memory, (kind, image)) == (kind, image)
        alone = own or size > slab // 2
        assert not alone or offset == 0 and not held.get(memory)
        assert not any(a < offset + size and offset < a + n for a, n in held.get(memory, ()))
        assert not any((a // page <= (offset + size - 1) // page and offset // page <= (a + n - 1) // page) for mem, places in held.items() if mem == memory and kinds[mem][1] != image for a, n in places)
        held.setdefault(memory, set()).add((offset, size))
        seen.append((memory, offset, size, alone))
    return made


made = sum(spread(pieces, list(range(24))))

# --- Bins: exact ones, and those in which every block is large enough
rng = random.Random(8)
sizes = [128 + i for i in range(3000)] + [(1 << k) + d for k in range(7, 38) for d in (-1, 0, 1, 17)] + [rng.randrange(128, 1 << rng.randrange(8, 39)) for _ in range(20000)]
[(*_, data)] = program.batch([], [(4, b"".join(struct.pack("<q", s) for s in sizes))], both=True)
lowest = lambda b: (1 << b // 16 + 7) + (b % 16 << b // 16 + 3)
for size, (exact, search, above, below) in zip(sizes, zip(*[iter(words(data))] * 4), strict=True):
    if size >= 128:
        assert lowest(exact) <= size < lowest(exact + 1) and lowest(search) >= size > lowest(search) - (1 << size.bit_length() - 5), size
    assert above == 64 - size.bit_length() and below == ((size & -size & 0xFFFFFFFF).bit_length() - 1 if size & 0xFFFFFFFF else 32), size

# --- Flushes and pages
spans = [(rng.randrange(1 << 20), rng.randrange(1 << 20), 1 << rng.randrange(9), rng.randrange(1, 1 << 20)) for _ in range(20000)]
spans += [(0, 0, 64, 100), (-5, 10, 64, 100), (100, 1, 64, 100), (99, 1 << 62, 64, 100), ((1 << 62), 1 << 62, 256, (1 << 63) - 1), (10, 10, 48, 100), (10, 10, 0, 100), (10, 10, -64, 100), (5, 5, 64, 0)]
[(*_, data)] = program.batch([], [(2, b"".join(struct.pack("<4q", *s) for s in spans))], both=True)
for (offset, size, atom, piece), (at, n) in zip(spans, zip(*[iter(words(data))] * 2), strict=True):
    if offset < 0 or size <= 0 or offset >= piece:
        assert (at, n) == (0, 0)
        continue
    a = atom if atom > 0 and atom & atom - 1 == 0 else 1
    until = min(offset + size, piece)
    assert at == offset // a * a and at + n == min(-(-until // a) * a, piece), (offset, size, atom, piece, at, n)
pairs = [(rng.randrange(1 << 30), 1 << rng.randrange(18)) for _ in range(2000)] + [(7, 0), (7, 3), (-7, 64), ((1 << 63) - 1, 4096)]
[(*_, data)] = program.batch([], [(3, b"".join(struct.pack("<2q", *p) for p in pairs))], both=True)
assert list(words(data)) == [-(-a // g) * g if a >= 0 and a < 1 << 62 and g > 0 and g & g - 1 == 0 else a for a, g in pairs]

# --- Types: 1 of the GPU, 2 visible, 4 coherent, 8 cached
types = [1, 2 | 4, 2 | 4 | 8, 1 | 2 | 4]
ask = lambda bits, required, wanted: program.batch([], [(6, 4, bits, required, wanted, struct.pack("<4q", *types))])[0][0]
assert [ask(15, 1, 0), ask(15, 2, 8), ask(15, 2, 1), ask(0b0110, 2, 1), ask(0b0001, 2, 0), ask(0, 1, 0)] == [0, 2, 3, 1, -1, -1]
for level in "O0", "O2":
    program.run(level=level)
program.no_floats()
program.prove("proof_memory", domains="interval")
print(f"WP-08 PASS: {steps} places are taken and given back without a common byte ({refused} have no room), and every piece is whole again; {made} pieces have only buffers or only images; {len(sizes)} sizes "
      f"are in the right bins, and {len(spans)} spans are flushed as they should")
