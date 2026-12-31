#!/usr/bin/env python3
"""WP-01, WP-02, WP-15, WP-18 (AT-VK-02, 06, 14, 16): handles that are never mistaken for others; barriers that are just those that Vulkan's rules of dependencies want, which are played through here for each
stage alone; and commands as they go over the wire, of which none is written that makes no sense."""

from pathlib import Path
import random
import re
import struct
import subprocess
import sys

from suite import ROOT, Program, spread

program = Program(Path(__file__).with_suffix(".npk"))
words = lambda data: struct.unpack(f"<{len(data) // 8}q", data)
numbers = lambda name: {k: int(v) for k, v in re.findall(r"^pub fixed int64:(\w+) = (-?\d+)i64;", (ROOT / "src/contracts" / name).read_text(), re.M)}
wire, types = numbers("wire_opcodes.npk"), numbers("types_limits.npk")

# --- The numbers are Vulkan's, and the C side has the same ones
subprocess.run([sys.executable, "-B", ROOT / "scripts/wire_header.py", "--check"], check=True)
assert len({v for k, v in wire.items() if k.startswith("OP_")}) == sum(k.startswith("OP_") for k in wire)
header = (ROOT / "driver/third_party/vulkan/vulkan_core.h").read_text()
khronos = {k: int(v, 0) for k, v in re.findall(r"\b(VK_\w+) = (-?(?:0x)?[0-9A-Fa-f]+)(?:ULL|,|$)", header, re.M)} | {k: int(v, 0) for k, v in re.findall(r"\b(VK_\w+) = (0x[0-9A-Fa-f]+|\d+)ULL;", header)}
NAMES = {
    "FORMAT_": lambda n: {"NONE": "VK_FORMAT_UNDEFINED", "NV12": "VK_FORMAT_G8_B8R8_2PLANE_420_UNORM", "P010": "VK_FORMAT_G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16"}.get(n, f"VK_FORMAT_{n}"),
    "BUFFER_": lambda n: "VK_BUFFER_USAGE_" + {"COPY_FROM": "TRANSFER_SRC", "COPY_TO": "TRANSFER_DST", "UNIFORM": "UNIFORM_BUFFER", "STORAGE": "STORAGE_BUFFER", "INDEX": "INDEX_BUFFER", "VERTEX": "VERTEX_BUFFER",
                                             "INDIRECT": "INDIRECT_BUFFER"}[n] + "_BIT",
    "IMAGE_": lambda n: "VK_IMAGE_USAGE_" + {"COPY_FROM": "TRANSFER_SRC", "COPY_TO": "TRANSFER_DST", "COLOR": "COLOR_ATTACHMENT", "DEPTH": "DEPTH_STENCIL_ATTACHMENT", "HOST_COPY": "HOST_TRANSFER"}.get(n, n) + "_BIT",
    "STAGE_": lambda n: "VK_PIPELINE_STAGE_2_" + {"NONE": "NONE", "INDIRECT": "DRAW_INDIRECT_BIT", "VERTEX": "VERTEX_SHADER_BIT", "FRAGMENT": "FRAGMENT_SHADER_BIT", "EARLY_DEPTH": "EARLY_FRAGMENT_TESTS_BIT",
                                                  "LATE_DEPTH": "LATE_FRAGMENT_TESTS_BIT", "COLOR": "COLOR_ATTACHMENT_OUTPUT_BIT", "COMPUTE": "COMPUTE_SHADER_BIT", "ALL": "ALL_COMMANDS_BIT", "INDEX": "INDEX_INPUT_BIT",
                                                  "ATTRIBUTES": "VERTEX_ATTRIBUTE_INPUT_BIT"}.get(n, n + "_BIT"),
    "ACCESS_": lambda n: "VK_ACCESS_2_" + {"NONE": "NONE", "INDIRECT_READ": "INDIRECT_COMMAND_READ_BIT", "ATTRIBUTE_READ": "VERTEX_ATTRIBUTE_READ_BIT", "COLOR_READ": "COLOR_ATTACHMENT_READ_BIT",
                                           "COLOR_WRITE": "COLOR_ATTACHMENT_WRITE_BIT", "DEPTH_READ": "DEPTH_STENCIL_ATTACHMENT_READ_BIT", "DEPTH_WRITE": "DEPTH_STENCIL_ATTACHMENT_WRITE_BIT",
                                           "COPY_READ": "TRANSFER_READ_BIT", "COPY_WRITE": "TRANSFER_WRITE_BIT", "SAMPLED_READ": "SHADER_SAMPLED_READ_BIT", "STORAGE_READ": "SHADER_STORAGE_READ_BIT",
                                           "STORAGE_WRITE": "SHADER_STORAGE_WRITE_BIT"}.get(n, n + "_BIT"),
    "LAYOUT_": lambda n: "VK_IMAGE_LAYOUT_" + {"COPY_FROM": "TRANSFER_SRC_OPTIMAL", "COPY_TO": "TRANSFER_DST_OPTIMAL", "READ_ONLY": "READ_ONLY_OPTIMAL", "ATTACHMENT": "ATTACHMENT_OPTIMAL", "PRESENT": "PRESENT_SRC_KHR"}.get(n, n),
    "MEMORY_": lambda n: "VK_MEMORY_PROPERTY_" + {"DEVICE": "DEVICE_LOCAL", "VISIBLE": "HOST_VISIBLE", "COHERENT": "HOST_COHERENT", "CACHED": "HOST_CACHED"}[n] + "_BIT"}
compared = 0
for prefix, name in NAMES.items():
    for k, v in types.items():
        if k.startswith(prefix):
            assert khronos[name(k.removeprefix(prefix))] == v, (k, v, name(k.removeprefix(prefix)))
            compared += 1
assert compared > 70 and types["ALL_WRITES"] == sum(v for k, v in types.items() if k.startswith("ACCESS_") and k.endswith("WRITE"))
assert types["VULKAN_1_3"] == 1 << 22 | 3 << 12 and types["VULKAN_1_4"] == 1 << 22 | 4 << 12
assert {k: wire[k] for k in ("IN_VERTEX", "IN_FRAGMENT", "IN_COMPUTE")} == {"IN_VERTEX": khronos["VK_SHADER_STAGE_VERTEX_BIT"], "IN_FRAGMENT": khronos["VK_SHADER_STAGE_FRAGMENT_BIT"], "IN_COMPUTE": khronos["VK_SHADER_STAGE_COMPUTE_BIT"]}
assert wire["STAGING_AT"] == wire["CMD_AREA_BYTES"] + wire["RESP_AREA_BYTES"] and wire["MOST_BATCH_BYTES"] < wire["CMD_AREA_BYTES"] - 200


# --- Handles
def handles(seed: int) -> int:
    rng = random.Random(seed)
    first = rng.choice((1, 7, 4000000000))
    steps, checks = [], []
    live, waiting, past, frame, over = {}, [], [], 0, 0
    count = 0
    for _ in range(3000):
        what = rng.random()
        if what < 0.4:
            steps.append((0, 0, rng.randrange(1, 4), 0))
            checks.append(("new", steps[-1][2]))
        elif what < 0.7:
            steps.append((1, ("any", rng.random()), None, frame))
            checks.append(("retire",))
        elif what < 0.8:
            frame += 1
            done = max(over, frame - rng.randrange(4))
            over = done
            steps.append((2, done, 0, 0))
            checks.append(("over", done))
        else:
            steps.append((3, ("any", rng.random()), None, 0))
            checks.append(("ask",))
    # Handles are known when they come, and every table gives the same ones: so step by step, by a table of the rules
    free, places, answers, given = [], [], [], []
    for i, step in enumerate(steps):
        kind = step[2]
        if step[0] == 0:
            if free:
                slot = free.pop()
            else:
                slot = len(places)
                places.append(first)
            handle = places[slot] << 32 | slot
            live[handle] = kind
            given.append((handle, kind))
            answers.append(handle)
        elif step[0] == 2:
            gone = 0
            while waiting and waiting[0][1] <= step[1]:
                handle, _ = waiting.pop(0)
                gone += 1
                if places[handle & 0xFFFFFFFF] < 0xFFFFFFFF:
                    places[handle & 0xFFFFFFFF] += 1
                    free.append(handle & 0xFFFFFFFF)
            answers.append(gone)
        else:
            handle, kind = given[int(step[1][1] * len(given))] if given else (first << 32, 1)
            kind = kind if step[1][1] * 1000 % 1 < 0.9 else kind % 3 + 1        # sometimes for something else
            steps[i] = (step[0], handle, kind, step[3])
            good = live.get(handle) == kind
            answers.append(int(good))
            if step[0] == 1 and good:
                del live[handle]
                waiting.append((handle, step[3]))
    signed = lambda v: v - (1 << 64) if v >> 63 else v
    [(alive, following, _, _, data)] = program.batch([], [(1, first, b"".join(struct.pack("<4q", a, signed(b), c, d) for a, b, c, d in steps))], both=seed % 5 == 0)
    assert list(words(data)) == [signed(a) for a in answers], seed
    assert alive == len(live) and following == max([first, *places]) + 1
    return len(given)


given = sum(spread(handles, list(range(30))))

# --- Barriers. How a thing may be used: stages, accesses, and the layout of an image
S = {k[6:]: v for k, v in types.items() if k.startswith("STAGE_")}
A = {k[7:]: v for k, v in types.items() if k.startswith("ACCESS_")}
L = {k[7:]: v for k, v in types.items() if k.startswith("LAYOUT_")}
BUFFER_USES = [(S["VERTEX"], A["STORAGE_READ"]), (S["FRAGMENT"], A["STORAGE_READ"]), (S["VERTEX"] | S["FRAGMENT"], A["UNIFORM_READ"]), (S["COMPUTE"], A["STORAGE_READ"]), (S["COMPUTE"], A["STORAGE_READ"] | A["STORAGE_WRITE"]),
               (S["COPY"], A["COPY_WRITE"]), (S["COPY"], A["COPY_READ"]), (S["INDEX"], A["INDEX_READ"]), (S["INDIRECT"], A["INDIRECT_READ"]), (S["HOST"], A["HOST_READ"]), (S["COMPUTE"], A["STORAGE_WRITE"]),
               (S["VERTEX"] | S["FRAGMENT"], A["STORAGE_READ"] | A["STORAGE_WRITE"])]
IMAGE_USES = [(S["FRAGMENT"], A["SAMPLED_READ"], L["READ_ONLY"]), (S["VERTEX"], A["SAMPLED_READ"], L["READ_ONLY"]), (S["COMPUTE"], A["SAMPLED_READ"], L["READ_ONLY"]), (S["COPY"], A["COPY_WRITE"], L["COPY_TO"]),
              (S["COPY"], A["COPY_READ"], L["COPY_FROM"]), (S["COLOR"], A["COLOR_READ"] | A["COLOR_WRITE"], L["ATTACHMENT"]), (S["EARLY_DEPTH"] | S["LATE_DEPTH"], A["DEPTH_READ"] | A["DEPTH_WRITE"], L["ATTACHMENT"]),
              (S["COMPUTE"], A["STORAGE_WRITE"], L["GENERAL"]), (S["COMPUTE"], A["STORAGE_READ"], L["GENERAL"]), (S["NONE"], A["NONE"], L["PRESENT"])]
bits = lambda v: [1 << i for i in range(64) if v >> i & 1]


class Memory:
    """One thing by the rules of synchronisation: what a stage did is over for another one when barriers lead from the one to the other, and can be seen when it had reached memory on that way"""

    def __init__(self):
        self.before = []                # what was done: whether it wrote, its stage and accesses, the stages for which it is over, whether it is in memory, and who sees it

    def barrier(self, b: tuple, turns: bool) -> None:
        stages, access, to, to_access = b
        for d in self.before:
            if stages & (d["stage"] | d["over"]):
                if d["writes"] & ~access == 0 or d["there"]:
                    d["there"] = True
                    d["seen"] |= {(s, a) for s in bits(to) for a in bits(to_access)}
                d["over"] |= to
            elif turns:
                assert False, "the layout changes while somebody still uses it"
        if turns:
            assert all(d["there"] for d in self.before if d["writes"]), "the layout changes before a write is in memory"
            self.before = [dict(writes=1, stage=0, over=to, there=True, seen={(s, a) for s in bits(to) for a in bits(to_access)})]

    def wants(self, stages: int, access: int) -> bool:
        """Whether something is missing for this use"""
        writes = access & types["ALL_WRITES"]
        for d in self.before:
            if d["writes"] or writes:
                if any(not d["over"] & s for s in bits(stages)):
                    return True
                if d["writes"] and not writes and any((s, a) not in d["seen"] for s in bits(stages) for a in bits(access)):
                    return True
                if d["writes"] and not d["there"]:
                    return True
        return False

    def use(self, stages: int, access: int) -> None:
        writes = access & types["ALL_WRITES"]
        if writes:
            self.before = []
        self.before += [dict(writes=writes, stage=s, over=0, there=not writes, seen=set()) for s in bits(stages)]


def barriers(seed: int) -> tuple[int, int]:
    rng = random.Random(100 + seed)
    image = rng.random() < 0.6
    few = rng.sample(IMAGE_USES if image else BUFFER_USES, rng.randrange(2, 7))
    uses = [(*u, L["UNDEFINED"])[:3] for u in rng.choices(few, k=60)]
    forget = [image and rng.random() < 0.15 and u[1] & types["ALL_WRITES"] != 0 for u in uses]
    # What was shown comes back by a semaphore
    steps = [v for u, f in zip(uses, forget) for v in ((*u, f), *([(S["COLOR"], 0, u[2], 2)] if u[2] == L["PRESENT"] else []))]
    [(other, beyond, _, _, data)] = program.batch([], [(2, b"".join(struct.pack("<4q", *s) for s in steps))], both=seed % 10 == 0)
    assert other == beyond == 1
    memory, layout, needed = Memory(), L["UNDEFINED"], 0
    for i, ((stages, access, want), f, (is_needed, *b, old, new)) in enumerate(zip(uses, forget, zip(*[iter(words(data))] * 7), strict=True)):
        where = seed, i, uses[max(i - 4, 0):i + 1]
        turns = want != layout
        missing = memory.wants(stages, access)
        assert bool(is_needed) == (missing or turns), (where, is_needed, missing, turns)
        if is_needed:
            needed += 1
            assert b[2:] == [stages, access] and new == want and old == (L["UNDEFINED"] if f else layout), where
            # After a read there is nothing to be put into memory
            assert b[1] & ~types["ALL_WRITES"] == 0
            memory.barrier(tuple(b), turns or bool(f))
        assert not memory.wants(stages, access), (where, b)
        memory.use(stages, access)
        if want == L["PRESENT"]:
            memory.before = [dict(writes=1, stage=S["COLOR"], over=0, there=True, seen=set())]
        layout = want
    return len(uses), needed


results = spread(barriers, list(range(1500)))
uses, needed = (sum(r[i] for r in results) for i in (0, 1))
W, R1, R2 = (S["COMPUTE"], A["STORAGE_WRITE"], 0), (S["VERTEX"], A["STORAGE_READ"], 0), (S["FRAGMENT"], A["STORAGE_READ"], 0)
[(*_, data)] = program.batch([], [(2, b"".join(struct.pack("<4q", *u, 0) for u in (R1, W, R1, R1, R2, R1, R2, W)))])
said = list(zip(*[iter(words(data))] * 7))
assert [s[0] for s in said] == [0, 1, 1, 0, 1, 0, 0, 1]
assert said[1][1:5] == (S["VERTEX"], 0, *W[:2]) and said[4][1:5] == (*W[:2], *R2[:2]) and said[7][1:5] == (S["VERTEX"] | S["FRAGMENT"], 0, *W[:2])

# --- Commands
OP = {k[3:]: v for k, v in wire.items() if k.startswith("OP_")}
IMG, BUF, PIPE = 1 << 32 | 5, 1 << 32 | 6, 1 << 32 | 7
one = lambda name, *fields: struct.pack(f"<{2 + len(fields)}q", OP[name], len(fields), *fields)
render = one("BEGIN_RENDERING", 0, 0, 640, 480, 1, 0, 0, 0, IMG, 1)
good = [render, one("BIND_PIPELINE", PIPE), one("VIEWPORT", 0, 0, 640, 480, 0, 0, 640, 480), one("PUSH_CONSTANTS", 4, 12, 0x0807060504030201, 0x0C0B0A09), one("PUSH_DESCRIPTORS", 2, 2, BUF, 256, 1024, 0), one("BIND_FRAME", 256),
        one("BIND_VERTICES", 1, BUF, 64), one("BIND_INDEX", BUF, 4, 2), one("DRAW", 4, 100, 0, 7), one("DRAW_INDEXED", 6, 2, 3, -5, 1), one("END_RENDERING"), one("DISPATCH", 3, 2, 1), one("COPY_BUFFER", BUF, 0, BUF + 1, 16, 64),
        one("COPY_TO_IMAGE", BUF, 256, 64, IMG, 0, 8, 9, 33, 34), one("COPY_FROM_IMAGE", IMG, 0, 1, 2, 3, 4, BUF, 0, 64), one("COPY_IMAGE", IMG, 1, 2, IMG + 1, 3, 4, 5, 6), one("CLEAR_IMAGE", IMG),
        one("STAGE", wire["STAGING_AT"], 100, BUF, 0), one("TIMESTAMP", 3), one("BARRIERS", IMG, BUF)]
[(fault, _, _, _, data)] = program.batch([], [(3, b"".join(good))], both=True)
assert fault == 0
at, seen, w = 0, [], words(data)
while at < len(w):
    n = w[at] >> 33
    seen.append((w[at] & 0xFFFF, *w[at + 1:at + n]))
    at += n
two = lambda a, b: b << 32 | a
want = [(OP["BEGIN_RENDERING"], 0, 0, 640, 480, 1, 0, 0, 0, IMG, 1, two(1, 2), two(3, 4)), (OP["BIND_PIPELINE"], PIPE), (OP["VIEWPORT"], 0, 0, 640, 480, 0, 0, 640, 480), (OP["PUSH_CONSTANTS"], 4, 12, 0x0807060504030201, 0x0C0B0A09),
        (OP["PUSH_DESCRIPTORS"], 2, 2 << 32, BUF, 256, 1024, 0, 2 << 32 | 1, BUF, 256, 1024, 0), *((struct.unpack_from("<q", c)[0], *struct.unpack(f"<{len(c) // 8 - 2}q", c[16:])) for c in good[5:16]),
        (OP["CLEAR_IMAGE"], IMG, two(1, 2), two(3, 4)), (OP["STAGE"], wire["STAGING_AT"], 100, BUF, 0), (OP["TIMESTAMP"], 3), (OP["BARRIERS"], 1, 1, IMG, 1, 2, 3, 4, 5, 6, 7, 8, BUF, 11, 12, 13, 14)]
assert seen == want, [(a, b) for a, b in zip(seen, want) if a != b][:2]
bind = one("BIND_PIPELINE", PIPE)
wrong = {"InRendering": [[render, c] for c in (render, *good[11:17], good[19])], "NotInRendering": [[bind, c] for c in (good[2], good[8], good[9], good[10])],
         "NoPipeline": [[render, c] for c in (good[3], good[4], good[5], good[8], good[9])] + [[good[11]]],
         "BadValue": [[one("BEGIN_RENDERING", *v)] for v in ((0, 0, 0, 5, 1, 0, 0, 0, IMG, 1), (-1, 0, 5, 5, 1, 0, 0, 0, IMG, 1), (0, 0, 5, 5, 0, 0, 0, 0), (0, 0, 5, 5, 5, 0, 0, 0, *[IMG, 1] * 5), (0, 0, 70000, 5, 1, 0, 0, 0, IMG, 1))] +
         [[render, bind, one("VIEWPORT", *v)] for v in ((0, 0, 0, 5, 0, 0, 5, 5), (0, 0, 5, 5, -1, 0, 5, 5), (0, 0, 5, 5, 60000, 0, 6000, 5), (0, 0, 20000, 5, 0, 0, 5, 5))] +
         [[bind, one("PUSH_CONSTANTS", o, n, *[0] * 40)] for o, n in ((0, 0), (0, 3), (2, 4), (0, 260), (252, 8), (-4, 4))] + [[bind, one("PUSH_DESCRIPTORS", *v)] for v in ((0, 2, BUF, 0, 4, 0), (33, 2, BUF, 0, 4, 0), (1, 0, BUF, 0, 4, 0),
          (1, 6, BUF, 0, 4, 0), (1, 2, 0, 0, 4, 0), (1, 2, BUF, -1, 4, 0), (1, 2, BUF, 0, 0, 0), (1, 5, IMG, 0, 0, 0))] + [[bind, one("BIND_FRAME", -1)], [one("BIND_PIPELINE", 0)], [one("BIND_VERTICES", 8, BUF, 0)], [one("BIND_VERTICES", 0, 0, 0)],
          [one("BIND_INDEX", BUF, 1, 2)], [one("BIND_INDEX", BUF, 0, 3)], [render, bind, one("DRAW", 1 << 32, 1, 0, 0)], [render, bind, one("DRAW", 1, -1, 0, 0)], [render, bind, one("DRAW_INDEXED", 1, 1, 0, 1 << 31, 0)],
          [bind, one("DISPATCH", 65536, 1, 1)], [one("COPY_BUFFER", BUF, 0, BUF, 0, 0)], [one("COPY_BUFFER", BUF, 1 << 50, BUF, 0, 4)], [one("COPY_TO_IMAGE", BUF, 0, 10, IMG, 0, 0, 0, 11, 1)],
          [one("COPY_TO_IMAGE", BUF, 0, 10, IMG, 15, 0, 0, 1, 1)], [one("COPY_FROM_IMAGE", IMG, 0, 0, 0, 0, 1, BUF, 0, 9)], [one("COPY_IMAGE", IMG, 0, 0, IMG, 0, 0, 1, 1)], [one("CLEAR_IMAGE", 0)],
          [one("STAGE", 0, 100, BUF, 0)], [one("STAGE", wire["SHM_BYTES"] - 50, 100, BUF, 0)], [one("STAGE", wire["STAGING_AT"], 0, BUF, 0)], [one("TIMESTAMP", 64)]]}
FAULTS = ["None", "Full", "InRendering", "NotInRendering", "NoPipeline", "BadValue"]
tried = [(name, c) for name, cases in wrong.items() for c in cases]
for (name, c), (fault, at, _, _, data) in zip(tried, program.batch([], [(3, b"".join(c)) for _, c in tried], both=True)):
    # What was wrong isn't there, and all before it is
    before = program.batch([], [(3, b"".join(c[:-1]))])[0][4]
    assert FAULTS[fault] == name and at == len(c) - 1 and data == before, (name, FAULTS[fault], at, len(c))
[(fault, size, *_), (full, *_)] = program.batch([], [(4, 1000, b""), (4, 30000, b"")])
assert fault == 0 and size == 13 + 2 + 1000 * 5 + 1 and FAULTS[full] == "Full"
program.no_floats()
for level in "O0", "O2":
    program.run(level=level)
program.prove("proof_barriers", domains="interval")
print(f"WP-15 PASS: {compared} numbers are Khronos'; {given} handles are never mistaken for one another; {uses} uses of buffers and images get the {needed} barriers that they need and no other; {len(good)} kinds of "
      f"commands are on the wire as they were said, and {len(tried)} that make no sense are not")
