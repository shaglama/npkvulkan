#!/usr/bin/env python3
"""WP-16, WP-17 (AT-VK-14, AT-VK-15): frames as graphs of passes. Random ones are played through by Vulkan's rules, for each piece of the memory that images of a frame share: every pass finds in each image
what the passes before it left there, nothing is read or written too early, and only passes are left out whose results nobody ever sees. A frame like the last one makes no new image."""

from pathlib import Path
import random
import struct

from suite import Program, spread
from sync_rules import Memory
from vulkan import W, cmd

program = Program(Path(__file__).with_suffix(".npk"))
WRITES = W["ALL_WRITES"]
FAULTS = "None OutsidePass TwoLayouts Unwritten BadCommands BadThing TooMuch".split()
OPS = {W[k]: k[3:] for k in W if k.startswith("OP_")}
S = {k[6:]: v for k, v in W.items() if k.startswith("STAGE_")}
A = {k[7:]: v for k, v in W.items() if k.startswith("ACCESS_")}
L = {k[7:]: v for k, v in W.items() if k.startswith("LAYOUT_")}
DEPTH_STAGES = S["EARLY_DEPTH"] | S["LATE_DEPTH"]
outside = lambda slot: 5 << 32 | slot
IMAGES, BUFFERS = [outside(i) for i in range(4)], [outside(i) for i in range(10, 13)]
LEVELS = 3                               # of each image from outside
# Kinds of images of a frame: format, width, height, usage, and what they need
KINDS = [(44, 64, 64, 23, 16384, 64), (44, 32, 32, 23, 5000, 256), (126, 64, 64, 32, 16384, 4096), (44, 128, 64, 23, 40000, 1024), (9, 64, 64, 23, 4096, 1)]
words = lambda data: struct.unpack(f"<{len(data) // 8}q", data)


class Frame:
    """The steps for the program, and what each pass does: its uses are (thing, image?, level, stages, access, layout, forget)"""

    def __init__(self):
        self.steps, self.passes, self.images, self.sampled, self.left = [], [], [], {}, []
        self.touched = set()

    def step(self, what: int, *fields: int) -> None:
        self.steps += [what, len(fields), *fields]

    def image(self, kind: int) -> int:
        self.images.append(kind)
        self.step(1, *KINDS[kind])
        return -len(self.images)

    def begin(self, what: int, *fields: int, uses: list[tuple] = []) -> None:
        self.step(what, *fields)
        self.passes.append(list(uses))
        self.touched |= {u[0] for u in uses}

    def draw(self, colors: list[tuple[int, int]], depth: tuple[int, int] = (0, 0), covers: bool = True) -> None:
        # Outside of the area there is nothing to be lost in an image that no pass has used
        lost = lambda t, what: what & 3 != 0 and (covers or t < 0 and t not in self.touched)
        uses = [(t, 1, 0, S["COLOR"], A["COLOR_READ"] | A["COLOR_WRITE"], L["ATTACHMENT"], lost(t, what)) for t, what in colors]
        if depth[0]:
            uses.append((depth[0], 1, 0, DEPTH_STAGES, A["DEPTH_READ"] | A["DEPTH_WRITE"], L["ATTACHMENT"], lost(*depth)))
        self.begin(2, covers, *depth, *(v for c in colors for v in c), uses=uses)

    def use(self, *use: int) -> None:
        self.step(5, *use)
        self.touched.add(use[0])
        for i, u in enumerate(self.passes[-1]):
            if u[0] == use[0] and (u[2] == use[2] or -1 in (u[2], use[2])):
                assert u[5] == use[5]
                use = (*u[:2], min(u[2], use[2]), u[3] | use[3], u[4] | use[4], u[5], u[6] and use[6])
                self.passes[-1][i] = None
        self.passes[-1] = [u for u in self.passes[-1] if u] + [use]

    def sample(self, thing: int, stages: int = S["FRAGMENT"], level: int = -1) -> None:
        self.use(thing, 1, level, stages, A["SAMPLED_READ"], L["READ_ONLY"], 0)

    def end(self) -> None:
        self.step(8, len(self.passes) - 1)
        self.step(6)

    def alive(self) -> tuple[set[int], bool]:
        """The passes that somebody sees something of, found from what each reads; and whether all of that was ever written"""
        found, todo, written = set(), [p for p, uses in enumerate(self.passes) if any(u[0] > 0 and u[4] & WRITES for u in uses)], True
        ends = {}
        for t, *_ in self.left:
            assert t > 0
        while todo:
            p = todo.pop()
            if p in found:
                continue
            found.add(p)
            for u in self.passes[p]:
                if u[0] < 0 and not u[6]:
                    for q in range(p - 1, -1, -1):
                        [v] = [v for v in self.passes[q] if v[0] == u[0]] or [None]
                        if v and v[4] & WRITES:
                            todo.append(q)
                            if v[6]:
                                break
                    else:
                        written = False
        return found, written


def random_frame(rng: random.Random, sloppy: bool) -> Frame:
    f = Frame()
    images = [f.image(rng.randrange(len(KINDS))) for _ in range(rng.randrange(0, 9))]
    written = set()
    for _ in range(rng.randrange(1, 14)):
        colors = [t for t in images if f.images[-1 - t] != 2] + IMAGES
        readable = [t for t in images if t in written and f.images[-1 - t] != 2] + IMAGES if not sloppy or rng.random() < 0.95 else images + IMAGES
        kind = rng.random()
        used = set()
        if kind < 0.6:
            covers = rng.random() < 0.8
            chosen = rng.sample(colors, rng.choice([1, 1, 1, 2]))
            what = [(t, (rng.choice([0, 1, 2]) if t in written or t > 0 else rng.choice([1, 2])) | rng.choice([0, 0, 4])) for t in chosen]
            depths = [t for t in images if f.images[-1 - t] == 2]
            depth = (0, 0)
            if depths and rng.random() < 0.5:
                t = rng.choice(depths)
                depth = t, rng.choice([0, 1]) if t in written else 1
            f.draw(what, depth, covers)
            used |= {t for t, _ in what} | {depth[0]}
            stages = [S["FRAGMENT"], S["VERTEX"], S["FRAGMENT"] | S["VERTEX"]]
            written |= used
        elif kind < 0.8:
            f.begin(3)
            stages = [S["COMPUTE"]]
            if rng.random() < 0.5:
                t = rng.choice(colors)
                f.use(t, 1, 0, S["COMPUTE"], A["STORAGE_WRITE"], L["GENERAL"], int(t not in written))
                used.add(t)
                written.add(t)
            b = rng.choice(BUFFERS)
            f.use(b, 0, 0, S["COMPUTE"], rng.choice([A["STORAGE_READ"], A["STORAGE_WRITE"], A["STORAGE_READ"] | A["STORAGE_WRITE"]]), 0, 0)
        else:
            f.begin(4)
            stages = []
            t = rng.choice(colors)
            level = rng.randrange(LEVELS) if t > 0 else 0
            f.use(t, 1, level, S["COPY"], A["COPY_WRITE"], L["COPY_TO"], int(t < 0 and t not in written or rng.random() < 0.2))
            used.add(t)
            written.add(t)
            others = [t for t in readable if t not in used]
            if others:
                f.use(rng.choice(others), 1, 0, S["COPY"], A["COPY_READ"], L["COPY_FROM"], 0)
            f.use(rng.choice(BUFFERS), 0, 0, S["COPY"], A["COPY_READ"], 0, 0)
        for t in rng.sample(readable, min(len(readable), rng.randrange(4))):
            if t not in used and stages:
                for _ in range(rng.choice([1, 1, 1, 2, 3])):
                    f.sample(t, rng.choice(stages), rng.choice([-1, -1, 0, 1]) if t > 0 else rng.choice([-1, 0]))
        if stages and rng.random() < 0.3:
            f.use(rng.choice(BUFFERS), 0, 0, stages[0], A["STORAGE_READ"], 0, 0)
        f.end()
    if rng.random() < 0.6:
        t = rng.choice(IMAGES)
        f.left.append((t, S["FRAGMENT"], A["SAMPLED_READ"], L["READ_ONLY"]))
        f.step(7, *f.left[-1])
    f.step(9)
    return f


class Machine:
    """What the commands of all frames do to memory"""

    def __init__(self, images: dict[int, tuple[int, int]]):
        self.images = images            # of frames: handle -> place, size
        edges = sorted({e for at, size in images.values() for e in (at, at + size)})
        self.cells = {(a, b): Memory(WRITES) for a, b in zip(edges, edges[1:])}
        self.owner = dict.fromkeys(self.cells)
        self.others = {}
        self.layout = {}
        self.merged = 0

    def parts(self, handle: int, level: int) -> list[Memory]:
        if handle in self.images:
            at, size = self.images[handle]
            return [m for (a, b), m in self.cells.items() if a >= at and b <= at + size]
        return [self.others.setdefault((handle, level), Memory(WRITES))]

    def owned(self, handle: int, name: tuple, begins: bool) -> None:
        at, size = self.images[handle]
        for (a, b) in self.cells:
            if a >= at and b <= at + size:
                if begins:
                    self.owner[a, b] = name
                assert self.owner[a, b] == name, f"{name} finds what {self.owner[a, b]} left"

    def use(self, u: tuple, handle: int) -> None:
        thing, is_image, level, stages, access, layout, forget = u
        if level == -1:
            for level in range(LEVELS if thing > 0 else 1):
                self.use((*u[:2], level, *u[3:]), handle)
            return
        if is_image:
            assert self.layout.get((handle, level), 0) == layout, (u, self.layout.get((handle, level)))
        for m in self.parts(handle, level):
            assert not m.wants(stages, access), (u, m.before)
        for m in self.parts(handle, level):
            m.use(stages, access)

    def command(self, op: str, f: tuple[int, ...]) -> None:
        if op == "MEMORY_BARRIER":
            for m in [*self.cells.values(), *self.others.values()]:
                m.barrier(f, False)
        else:
            assert f[0] + f[1] > 0
            once = [(f[2 + 9 * i], level) for i in range(f[0]) for level in range(f[9 + 9 * i], f[9 + 9 * i] + f[10 + 9 * i])]
            assert len(set(once)) == len(once), "two at the same time for the same level"
            for i in range(f[0]):
                handle, *b, old, new, level, levels = f[2 + 9 * i:][:9]
                assert 1 <= levels <= (1 if handle in self.images else LEVELS)
                self.merged += levels - 1
                for level in range(level, level + levels):
                    assert old in (0, self.layout.get((handle, level), 0)), "the layout before is another one"
                    for m in self.parts(handle, level):
                        m.barrier(tuple(b), old == 0 or old != new)
                    self.layout[handle, level] = new
            for i in range(f[1]):
                handle, *b = f[2 + 9 * f[0] + 5 * i:][:5]
                for m in self.parts(handle, 0):
                    m.barrier(tuple(b), False)


def answers(data: bytes, frames: list[Frame]) -> list[dict]:
    w, at, out = words(data), 0, []
    for _ in frames:
        fault, culled, most, made, n = w[at:at + 5]
        at += 5
        images = [w[at + 4 * i:at + 4 * i + 4] for i in range(n)]
        at += 4 * n
        size = w[at]
        stream, k = w[at + 1:at + 1 + size], 0
        at += 1 + size
        commands = []
        while k < len(stream):
            fields = (stream[k] >> 33) - 1
            commands.append((OPS[stream[k] & 0xFFFF], stream[k + 1:k + 1 + fields]))
            k += 1 + fields
        out.append(dict(fault=FAULTS[fault], culled=culled, most=most, made=made, images=images, commands=commands))
    assert at == len(w)
    return out


def run(frames: list[Frame], both: bool = False) -> tuple[int, int, int, int]:
    begin = [v for h in IMAGES for v in (10, 2, h, LEVELS)] + [v for h in BUFFERS for v in (10, 2, h, 1)]
    steps = begin + [v for f in frames for v in f.steps]
    [(*_, data)] = program.batch([], [(0, struct.pack(f"<{len(steps)}q", *steps))], both=both)
    said = answers(data, frames)
    images = {}
    for f, a in zip(frames, said):
        for kind, (first, offset, size, handle) in zip(f.images, a["images"]):
            if first >= 0:
                assert (size, 0) == (KINDS[kind][4], offset % KINDS[kind][5]) and images.setdefault(handle, (offset, size)) == (offset, size)
    machine = Machine(images)
    passes = culled = shared = 0
    for number, (f, a) in enumerate(zip(frames, said)):
        alive, written = f.alive()
        assert (a["fault"] == "None") == written and a["fault"] in ("None", "Unwritten"), (a["fault"], written)
        if not written:
            assert not a["commands"]
            continue
        assert a["culled"] == len(f.passes) - len(alive) and a["most"] >= 0, (a["culled"], a["most"], len(f.passes), alive)
        passes, culled = passes + len(f.passes), culled + a["culled"]
        shared += sum(size for first, _, size, _ in a["images"] if first >= 0) - a["most"]
        handle = lambda t: t if t >= 0 else a["images"][-1 - t][3]
        seen = []
        for op, fields in a["commands"]:
            if op in ("BARRIERS", "MEMORY_BARRIER"):
                machine.command(op, fields)
            elif op == "TIMESTAMP":
                p = fields[0]
                seen.append(p)
                for u in f.passes[p]:
                    if u[0] < 0:
                        machine.owned(handle(u[0]), (number, u[0]), bool(u[6]))
                    machine.use(u, handle(u[0]))
            elif op == "BEGIN_RENDERING":
                p = min(alive - set(seen))
                want = [(handle(u[0]), u[3]) for u in f.passes[p]]
                assert [(fields[8 + 4 * i], S["COLOR"]) for i in range(fields[4])] + [(fields[5], DEPTH_STAGES)] * (fields[5] != 0) == want[:fields[4] + (fields[5] != 0)], (fields, want)
        assert seen == sorted(alive), (seen, alive)
        for t, stages, access, layout in f.left:
            machine.use((t, 1, -1, stages, access, layout, 0), t)
    return passes, culled, shared, machine.merged


def many(seed: int) -> tuple[int, int, int, int]:
    rng = random.Random(seed)
    return run([random_frame(rng, sloppy=seed % 4 == 0) for _ in range(rng.randrange(1, 7))], both=seed % 8 == 0)


# --- A user interface: pages of glyphs come in, shadows are drawn, then everything, and a part of that is blurred
def interface() -> Frame:
    f = Frame()
    page, target = IMAGES[0], IMAGES[1]
    layer, depth, blur = f.image(3), f.image(2), [f.image(k) for k in (0, 1, 0)]
    unused = f.image(3)
    f.begin(4)
    f.use(page, 1, 0, S["COPY"], A["COPY_WRITE"], L["COPY_TO"], 0)
    f.use(BUFFERS[0], 0, 0, S["COPY"], A["COPY_READ"], 0, 0)
    f.end()
    f.draw([(unused, 1)])                   # nobody ever looks at this one
    f.end()
    f.draw([(layer, 1)], (depth, 1 | 4))
    f.sample(page)
    f.end()
    for to, from_ in zip(blur, [layer, *blur]):
        f.draw([(to, 2)])
        f.sample(from_)
        f.end()
    f.draw([(target, 1)])
    f.sample(blur[-1])
    f.sample(page)
    f.end()
    f.left.append((target, S["COPY"], A["COPY_READ"], L["COPY_FROM"]))
    f.step(7, *f.left[-1])
    f.step(9)
    return f


frames = [interface() for _ in range(4)]
assert run(frames, both=True)[1] == 4
[(made, *_, data)] = program.batch([], [(0, b"".join(struct.pack("<4q", 10, 2, h, LEVELS) for h in IMAGES + BUFFERS) + struct.pack(f"<{sum(len(f.steps) for f in frames)}q", *(v for f in frames for v in f.steps)))])
said = answers(data, frames)
assert [a["made"] for a in said] == [5] * 4 and said[0]["most"] == 40960 + 16384 < sum(KINDS[k][4] for k in frames[0].images[:5]), said[0]["most"]
kinds = [[op for op, _ in a["commands"]] for a in said]
assert kinds[1] == kinds[2] == kinds[3] and said[2]["commands"] == said[3]["commands"]
# Each blur waits only for what it reads and for whose place it takes
assert kinds[3].count("BARRIERS") == 7 and kinds[3].count("MEMORY_BARRIER") == 4, (kinds[3].count("BARRIERS"), kinds[3].count("MEMORY_BARRIER"))

results = spread(many, list(range(1200)))
passes, culled, shared, merged = (sum(r[i] for r in results) for i in range(4))
assert culled > 300 and shared > 1 << 20 and merged > 300, merged

# --- What makes no sense
draw = lambda *more: [2, 5, 1, 0, 0, IMAGES[0], 1, *more]
for steps, fault in [
    ([*draw(), 9, 0], "OutsidePass"), ([6, 0, 9, 0], "OutsidePass"), ([*draw(), *draw(), 6, 0, 9, 0], "OutsidePass"), ([5, 7, IMAGES[0], 1, 0, 1, 0, 1, 0, 9, 0], "OutsidePass"),
    ([*draw(5, 7, IMAGES[0], 1, 0, S["FRAGMENT"], A["SAMPLED_READ"], L["READ_ONLY"], 0), 6, 0, 9, 0], "TwoLayouts"), ([*draw(5, 7, -1, 1, 0, 128, 1 << 32, 1, 0), 6, 0, 9, 0], "BadThing"),
    ([*draw(5, 7, 0, 1, 0, 128, 1 << 32, 1, 0), 6, 0, 9, 0], "BadThing"), ([*draw(5, 7, outside(99), 1, 0, 128, 1 << 32, 1, 0), 6, 0, 9, 0], "BadThing"),
    ([1, 6, *KINDS[0], *draw(5, 7, -1, 1, 0, 128, 1 << 32, L["READ_ONLY"], 0), 6, 0, 9, 0], "Unwritten"), ([*draw(8, 1, 64), 6, 0, 9, 0], "BadCommands"), ([1, 6, *KINDS[0]] * 1025 + [9, 0], "TooMuch"),
    ([3, 0, 6, 0] * 16385 + [9, 0], "TooMuch"), ([9, 0], "None")]:
    [(*_, data)] = program.batch([], [(0, struct.pack(f"<{len(steps) + 4}q", 10, 2, IMAGES[0], 1, *steps))])
    assert FAULTS[words(data)[0]] == fault and (fault == "None" or words(data)[4:6] == (0, 0)), (FAULTS[words(data)[0]], fault)

# --- An image of a frame in commands: what is pushed and copied gets its handle. And old ones go
f = Frame()
a, b, c = f.image(0), f.image(3), f.image(0)
f.draw([(a, 1)])
f.end()
f.begin(4)
f.use(a, 1, 0, S["COPY"], A["COPY_READ"], L["COPY_FROM"], 0)
f.use(b, 1, 0, S["COPY"], A["COPY_WRITE"], L["COPY_TO"], 1)
f.step(13, a, b)
f.end()
f.draw([(IMAGES[0], 0)])
f.sample(b)
f.step(12, 99)
f.step(11, W["TYPE_SAMPLED_IMAGE"], b)
f.end()
f.step(9)
steps = [10, 2, IMAGES[0], 1, *f.steps, 14, 1, 3, *[9, 0] * 5, 14, 1, 3]
[(*_, data)] = program.batch([], [(0, struct.pack(f"<{len(steps)}q", *steps))], both=True)
one = answers(data[:-8 * 7 * 6 - 0] if False else data[: 8 * (6 + 4 * 3 + words(data)[17])], [f])[0]
commands = dict(one["commands"])
image = [i[3] for i in one["images"]]
assert commands["COPY_IMAGE"] == (image[0], 0, 0, image[1], 0, 0, 8, 8) and commands["PUSH_DESCRIPTORS"] == (2, W["TYPE_STORAGE"] << 32, 77, 0, 4, 0, 1 | W["TYPE_SAMPLED_IMAGE"] << 32, image[1], 0, 0, 5) and image[2] == 0
rest = words(data)[6 + 4 * 3 + words(data)[17]:]
assert rest[0] == 0 and rest[-1] == 2, rest

print(f"WP-16 PASS: {passes} passes of 1200 programs run by Vulkan's rules, {culled} that nobody sees are left out, images of a frame share {shared >> 20} MiB, and {merged} barriers are for several levels at once; an interface's frame makes its images once, and 12 "
      "kinds of graphs that make no sense are refused")
