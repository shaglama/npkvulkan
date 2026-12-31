#!/usr/bin/env python3
"""WP-04, WP-05 (AT-VK-02, AT-VK-04 to 06): the driver alone, built with the address and undefined behaviour sanitizers, on Mesa's lavapipe under Khronos' validation layer. It needs nothing of
Vulkan to be built; it draws, computes and copies what is asked for, as Vulkan 1.4 and 1.3; a call with one wrong command does nothing at all, whatever is wrong with it, and the next one works."""

import hashlib
from pathlib import Path
import random
import re
import struct
import subprocess
import sys
import tempfile

from suite import ROOT, Program, spread
from vulkan import CODES, INTERFACE, VULKAN_1_3, VULKAN_1_4, W, Died, Driver, Refused, build, cmd, environment, failure, handle, hash_of

SHM, STAGING, REPLY = W["SHM_BYTES"], W["STAGING_AT"], W["CMD_AREA_BYTES"]
VISIBLE = W["MEMORY_VISIBLE"]

# --- What it is built from (AT-VK-04)
sums = [line.split() for line in (ROOT / "driver/third_party/SOURCE.txt").read_text().splitlines() if line.count("/") == 1 and len(line.split()) == 2]
assert len(sums) == 15 and all(hashlib.sha256((ROOT / "driver/third_party" / name).read_bytes()).hexdigest() == total for total, name in sums)
files = {p.name for p in (ROOT / "driver/third_party").rglob("*.h")}
assert files == {Path(name).name for _, name in sums}
with tempfile.TemporaryDirectory() as folder:       # nothing outside of the C library, npkdrv.h and the vendored headers is included
    deps = subprocess.run(["cc", "-M", "-D_GNU_SOURCE", "-isystem", ROOT.parent / "nitpick/sdk", "-isystem", ROOT / "driver/third_party", *(ROOT / "driver").glob("*.c")],
                          capture_output=True, text=True, check=True).stdout
    outside = {p for p in deps.replace("\\\n", " ").split() if ("vulkan" in p or "xcb" in p) and not p.startswith(str(ROOT.parent))}
    assert not outside, outside
build()             # with all warnings as errors, and optimized
path = build("--sanitize", "--fault-inject")

program = Program(ROOT / "tests/wp12_spirv.npk")
quad_vertex, colour_fragment, image_fragment, two_colour_fragment, sum_compute, pushed_fragment = [data[:-32] for *_, data in program.batch([], [(1, i, 256, b"") for i in range(6)])]


class Scene:
    """What the tests draw with: memory for everything, and a buffer that is read back."""

    def __init__(self, api: int, validation: bool = True, robust: bool = False, **env: str):
        self.robust = robust and W["PIPE_ROBUST"]
        self.d = Driver(path, environment(validation, **env), api)
        assert self.d.started == 0, (failure(self.d.started), self.d.said())
        self.slot = 0
        types = self.d.caps[W["CAPS_TYPES"]:][:self.d.caps[W["CAPS_TYPES"] - 1]]
        self.visible = next(i for i, t in enumerate(types) if t & VISIBLE)

    def new(self) -> int:
        self.slot += 1
        return handle(self.slot)

    def memory_for(self, thing: int, bind: str, mapped: bool) -> int:
        size, align, kinds, own = self.d.words(REPLY, 4)
        assert size > 0 and align & align - 1 == 0 and kinds >> self.visible & 1 and own in (0, 1, 2)
        memory = self.new()
        self.d.good(cmd("ALLOC_MEMORY", memory, size, self.visible, thing if own else 0, mapped), cmd(bind, thing, memory, 0))
        return memory

    def buffer(self, size: int, usage: int) -> int:
        b = self.new()
        self.d.good(cmd("CREATE_BUFFER", b, size, usage, REPLY))
        self.memory_for(b, "BIND_BUFFER", True)
        return b

    def image(self, form: int, width: int, height: int, usage: int, second: int = 0, levels: int = 1) -> int:
        i = self.new()
        self.d.good(cmd("CREATE_IMAGE", i, form, width, height, levels, usage, second, REPLY))
        self.memory_for(i, "BIND_IMAGE", False)
        return i

    def put(self, at: int, data: bytes) -> tuple[int, int]:
        self.d.shared[384 + at:384 + at + len(data)] = data
        return at, len(data)

    def layout(self, push: int, stages: int, table: bool, *bindings: tuple[int, int, int]) -> int:
        l = self.new()
        self.d.good(cmd("CREATE_LAYOUT", l, push, stages, table, len(bindings), 0, *(kind | number << 16 | s << 32 for number, kind, s in bindings)))
        return l

    def graphics(self, layout: int, vertex: bytes, fragment: bytes, form: int, blend: int = 0, depth: int = 0, compare: int = 0, flags: int = 1) -> int:
        p = self.new()
        flags |= self.robust
        v = self.put(STAGING, vertex)
        f = self.put(STAGING + 65536, fragment)
        self.d.good(cmd("CREATE_GRAPHICS", p, layout, *v, *f, flags, blend, compare, depth, 1, form, 0, 0, 0, 0, 0, REPLY))
        assert self.d.words(REPLY, 1)[0] > 0
        return p

    def read(self, b: int, size: int) -> bytes:
        self.d.finish()
        self.d.good(cmd("READ_MEMORY", b, 0, size, STAGING))
        return self.d.shared[384 + STAGING:384 + STAGING + size]


def image_barrier(image: int, before: tuple[int, int, int], after: tuple[int, int, int], levels: int = 1) -> list[int]:
    return [image, before[0], before[1], after[0], after[1], before[2], after[2], 0, levels]


NOTHING = 0, 0, W["LAYOUT_UNDEFINED"]
DRAWN = W["STAGE_COLOR"], W["ACCESS_COLOR_READ"] | W["ACCESS_COLOR_WRITE"], W["LAYOUT_ATTACHMENT"]
DEPTH = W["STAGE_EARLY_DEPTH"] | W["STAGE_LATE_DEPTH"], W["ACCESS_DEPTH_READ"] | W["ACCESS_DEPTH_WRITE"], W["LAYOUT_ATTACHMENT"]
COPIED = W["STAGE_COPY"], W["ACCESS_COPY_READ"], W["LAYOUT_COPY_FROM"]
COPIED_TO = W["STAGE_COPY"], W["ACCESS_COPY_WRITE"], W["LAYOUT_COPY_TO"]
CLEARED = W["STAGE_CLEAR"], W["ACCESS_COPY_WRITE"], W["LAYOUT_COPY_TO"]
SAMPLED = W["STAGE_FRAGMENT"], W["ACCESS_SAMPLED_READ"], W["LAYOUT_READ_ONLY"]
WIDTH, HEIGHT = 64, 48
BGRA, SRGB, D32 = W["FORMAT_B8G8R8A8_UNORM"], W["FORMAT_B8G8R8A8_SRGB"], W["FORMAT_D32_SFLOAT"]


def quad(x: float, y: float, w: float, h: float, z: float, rgba: tuple[float, ...], image: int = 0, sampler: int = 0) -> bytes:
    return struct.pack("<9f2I", x, y, w, h, z, *rgba, image, sampler)


def floats(*v: float) -> list[int]:
    return list(struct.unpack(f"<{len(v) // 2}q", struct.pack(f"<{len(v)}f", *v)))


def draw(s: Scene) -> tuple[list[list[int]], dict]:
    """The commands of a frame that uses nearly everything, and its things."""
    d = s.d
    quads = s.buffer(4096, W["BUFFER_STORAGE"] | W["BUFFER_COPY_TO"])
    back = s.buffer(WIDTH * HEIGHT * 4, W["BUFFER_COPY_TO"])
    texels = s.buffer(4096, W["BUFFER_COPY_FROM"])
    target = s.image(BGRA, WIDTH, HEIGHT, W["IMAGE_COLOR"] | W["IMAGE_COPY_FROM"], SRGB)
    depth = s.image(D32, WIDTH, HEIGHT, W["IMAGE_DEPTH"])
    picture = s.image(BGRA, 8, 8, W["IMAGE_SAMPLED"] | W["IMAGE_COPY_TO"])
    sampler = s.new()
    d.good(cmd("CREATE_SAMPLER", sampler, 0, 2, 0))
    d.good(cmd("TABLE_SAMPLER", 0, sampler, 4), cmd("TABLE_IMAGE", 0, picture, 4096))
    layout = s.layout(8, W["IN_VERTEX"], True, (0, W["TYPE_STORAGE"], W["IN_VERTEX"]))
    solid = s.graphics(layout, quad_vertex, colour_fragment, BGRA, 0, D32, W["COMPARE_GREATER_EQUAL"], W["PIPE_STRIP"] | W["PIPE_DEPTH_WRITE"])
    over = s.graphics(layout, quad_vertex, colour_fragment, BGRA, W["BLEND_OVER"], D32, W["COMPARE_GREATER_EQUAL"])
    image = s.graphics(layout, quad_vertex, image_fragment, BGRA, W["BLEND_OVER"], D32, W["COMPARE_GREATER_EQUAL"])
    two = s.graphics(layout, quad_vertex, two_colour_fragment, SRGB, W["BLEND_TWO_COLORS"], D32, W["COMPARE_GREATER_EQUAL"])
    records = b"".join([
        quad(0, 0, 32, 24, 0.5, (1, 0, 0, 1)), quad(16, 12, 32, 24, 0.25, (0, 1, 0, 1)),        # the second is behind the first
        quad(8, 8, 40, 8, 0.75, (0, 0, 0.5, 0.5)),                                              # half of what is there stays
        quad(48, 0, 16, 16, 0.75, (1, 1, 1, 1), 7, 1),                                          # each texel twice as large
        quad(40, 40, 8, 8, 0.75, (0.25, 0.5, 1, 1)),
    ])
    at = s.put(STAGING + 200000, records)
    texel_data = bytes(random.Random(5).randrange(256) if i % 4 != 3 else 255 for i in range(256))
    pixels = s.put(STAGING + 300000, texel_data)
    commands = [
        cmd("STAGE", *at, quads, 0), cmd("STAGE", *pixels, texels, 256),
        cmd("TIMESTAMP", 0),
        cmd("BARRIERS", 3, 0, *image_barrier(target, NOTHING, DRAWN), *image_barrier(depth, NOTHING, DEPTH), *image_barrier(picture, NOTHING, COPIED_TO)),
        cmd("COPY_TO_IMAGE", texels, 256, 8, picture, 0, 0, 0, 8, 8),
        cmd("BARRIERS", 1, 0, *image_barrier(picture, COPIED_TO, SAMPLED)),
        cmd("BEGIN_RENDERING", 0, 0, WIDTH, HEIGHT, 1, depth, W["RENDER_CLEAR"] | W["RENDER_FORGET"], 0, target, W["RENDER_CLEAR"], *floats(0, 0, 1, 1)),
        cmd("VIEWPORT", 0, 0, WIDTH, HEIGHT, 0, 0, WIDTH, HEIGHT),
        cmd("BIND_PIPELINE", solid), cmd("PUSH_CONSTANTS", 0, 8, *floats(WIDTH, HEIGHT)),
        cmd("PUSH_DESCRIPTORS", 1, W["TYPE_STORAGE"] << 32, quads, 0, 4096, 0),
        cmd("DRAW", 4, 2, 0, 0),
        cmd("BIND_PIPELINE", over), cmd("DRAW", 4, 1, 0, 2),
        cmd("BIND_PIPELINE", image), cmd("DRAW", 4, 1, 0, 3),
        cmd("END_RENDERING"),
        cmd("BARRIERS", 1, 0, *image_barrier(target, DRAWN, DRAWN)),
        cmd("BEGIN_RENDERING", 0, 0, WIDTH, HEIGHT, 1, 0, 0, 0, target, W["RENDER_LOAD"] | W["RENDER_SECOND"], 0, 0),
        cmd("END_RENDERING"),
        cmd("BARRIERS", 1, 0, *image_barrier(target, DRAWN, COPIED)),
        cmd("COPY_FROM_IMAGE", target, 0, 0, 0, WIDTH, HEIGHT, back, 0, WIDTH),
        cmd("BARRIERS", 0, 1, back, W["STAGE_COPY"], W["ACCESS_COPY_WRITE"], W["STAGE_HOST"], W["ACCESS_HOST_READ"]),
        cmd("TIMESTAMP", 1),
    ]
    return commands, dict(quads=quads, back=back, texels=texels, target=target, depth=depth, picture=picture, sampler=sampler, layout=layout, solid=solid, over=over, image=image, two=two,
                          texel_data=texel_data)


def expected(texels: bytes) -> bytes:
    """The same picture, a pixel at a time."""
    out = bytearray()
    for y in range(HEIGHT):
        for x in range(WIDTH):
            p = [255, 0, 0, 255]
            if 16 <= x < 48 and 12 <= y < 36:
                p = [0, 255, 0, 255]
            if x < 32 and y < 24:
                p = [0, 0, 255, 255]
            if 8 <= x < 48 and 8 <= y < 16:         # 0.5 times 255 is 127.5: either way
                p = [127.5 + p[0] / 2, p[1] / 2, p[2] / 2, 255]
            if x >= 48 and y < 16:
                p = list(texels[((y // 2) * 8 + (x - 48) // 2) * 4:][:4])
            out += bytes(round(v) for v in p)
    return bytes(out)


for api in VULKAN_1_4, VULKAN_1_3:
    s = Scene(api)
    d = s.d
    caps = d.caps
    assert caps[0] == W["CAPS_MAGIC"] and caps[1] == api and caps[W["CAPS_FLAGS"]] == 1 and caps[W["CAPS_FLAGS"] + 14] == 1, caps
    assert 128 <= caps[W["CAPS_NUMBERS"]] <= 256 and caps[W["CAPS_NUMBERS"] + 7] == 4096
    frame, things = draw(s)
    d.good(*frame, frame=True)
    got, want = s.read(things["back"], WIDTH * HEIGHT * 4), expected(things["texel_data"])
    assert all(abs(a - b) <= 1 for a, b in zip(got, want)), [(i // 4 % WIDTH, i // 4 // WIDTH, a, b) for i, (a, b) in enumerate(zip(got, want)) if abs(a - b) > 1][:5]

    # The times of the last frame that is over
    d.good(cmd("READ_TIMES", 3, REPLY + 64))
    number, begin, end, none = d.words(REPLY + 64, 4)
    assert number == d.value and 0 < begin <= end and none == 0

    # Sums, by a compute shader, and a copy from buffer to buffer
    storage = s.buffer(16384, W["BUFFER_STORAGE"] | W["BUFFER_COPY_FROM"] | W["BUFFER_COPY_TO"])
    result = s.buffer(8192, W["BUFFER_COPY_TO"])
    numbers = [random.Random(9).randrange(2**32) for _ in range(1024)]
    compute_layout = s.layout(0, 0, False, (0, W["TYPE_STORAGE"], W["IN_COMPUTE"]), (1, W["TYPE_STORAGE"], W["IN_COMPUTE"]))
    summing = s.new()
    d.good(cmd("CREATE_COMPUTE", summing, compute_layout, *s.put(STAGING, sum_compute), REPLY))
    d.good(cmd("STAGE", *s.put(STAGING, struct.pack("<1024I", *numbers)), storage, 0),
           cmd("BARRIERS", 0, 1, storage, W["STAGE_HOST"], W["ACCESS_HOST_WRITE"], W["STAGE_COMPUTE"], W["ACCESS_STORAGE_READ"]),
           cmd("BIND_PIPELINE", summing), cmd("PUSH_DESCRIPTORS", 2, W["TYPE_STORAGE"] << 32, storage, 0, 4096, 0, 1 | W["TYPE_STORAGE"] << 32, storage, 8192, 4096, 0), cmd("DISPATCH", 1, 1, 1),
           cmd("BARRIERS", 0, 1, storage, W["STAGE_COMPUTE"], W["ACCESS_STORAGE_WRITE"], W["STAGE_COPY"], W["ACCESS_COPY_READ"]),
           cmd("COPY_BUFFER", storage, 8192, result, 0, 4096),
           cmd("BARRIERS", 0, 1, result, W["STAGE_COPY"], W["ACCESS_COPY_WRITE"], W["STAGE_HOST"], W["ACCESS_HOST_READ"]), frame=True)
    sums, total = [], 0
    for n in numbers:
        total = (total + n) % 2**32
        sums.append(total)
    assert list(struct.unpack("<1024I", s.read(result, 4096))) == sums

    # Copies by the CPU, straight into an image, which then is copied on
    photo = s.image(BGRA, 100, 60, W["IMAGE_SAMPLED"] | W["IMAGE_HOST_COPY"] | W["IMAGE_COPY_FROM"] | W["IMAGE_COPY_TO"])
    other = s.image(BGRA, 100, 60, W["IMAGE_COPY_FROM"] | W["IMAGE_COPY_TO"])
    rows = random.Random(3).randbytes(100 * 60 * 4)
    s.put(STAGING, rows)
    d.good(cmd("UPLOAD_HOST", photo, 0, 0, 100, 60, STAGING, 100, 0, W["LAYOUT_READ_ONLY"]))
    s.put(STAGING, bytes(range(256)) * 8)
    d.good(cmd("UPLOAD_HOST", photo, 10, 20, 16, 7, STAGING + 4, 20, W["LAYOUT_READ_ONLY"], W["LAYOUT_READ_ONLY"]))
    back = s.buffer(100 * 60 * 4, W["BUFFER_COPY_TO"])
    d.good(cmd("BARRIERS", 2, 0, *image_barrier(photo, (0, 0, W["LAYOUT_READ_ONLY"]), COPIED), *image_barrier(other, NOTHING, CLEARED)),
           cmd("CLEAR_IMAGE", other, *floats(1, 0, 0, 0)),
           cmd("BARRIERS", 1, 0, *image_barrier(other, CLEARED, COPIED_TO)),
           cmd("COPY_IMAGE", photo, 0, 0, other, 3, 2, 90, 50), cmd("BARRIERS", 1, 0, *image_barrier(other, COPIED_TO, COPIED)),
           cmd("COPY_FROM_IMAGE", other, 0, 0, 0, 100, 60, back, 0, 100),
           cmd("BARRIERS", 0, 1, back, W["STAGE_COPY"], W["ACCESS_COPY_WRITE"], W["STAGE_HOST"], W["ACCESS_HOST_READ"]), frame=True)
    whole = [bytearray(rows[y * 400:][:400]) for y in range(60)]
    for y in range(7):
        whole[20 + y][40:104] = (bytes(range(256)) * 8)[4 + 80 * y:][:64]
    picture = [bytearray(bytes([0, 0, 255, 0]) * 100) for _ in range(60)]
    for y in range(50):
        picture[y + 2][12:372] = whole[y][:360]
    assert s.read(back, 24000) == b"".join(picture)

    # The pipeline cache goes to the host and back. That of lavapipe is empty: it says 32 bytes when it is asked how many, and 20 when it has written these 32
    d.good(cmd("CACHE_GET", STAGING, 1 << 20, REPLY))
    [size] = d.words(REPLY, 1)
    assert 20 <= size <= 1 << 20 and d.words(STAGING, 1)[0] == 32 | 1 << 32, size
    d.good(cmd("CACHE_SEED", STAGING, max(size, 32)), cmd("CACHE_GET", STAGING, 0, REPLY))
    assert d.words(REPLY, 1)[0] >= 32

    # Everything goes, and the counters say so
    d.good(cmd("COUNTERS", REPLY))
    errors, warnings, pipelines, sets, took, memories, live = d.words(REPLY, 7)
    assert (errors, warnings, pipelines, sets) == (0, 0, 5, 2) and took > 0 and live == s.slot and memories == 11, (d.words(REPLY, 7), d.said())
    code, said = d.close()
    assert code == 0 and not said, said

# --- What it refuses. Each of these calls has one thing wrong with it, and good commands before and behind that.
s = Scene(VULKAN_1_4)
d = s.d
frame, things = draw(s)
d.good(*frame, frame=True)
d.finish()
t = things
NV12 = W["FORMAT_NV12"]
video = s.image(NV12, 16, 8, W["IMAGE_SAMPLED"] | W["IMAGE_COPY_TO"])
matrix, plain = s.new(), s.new()
d.good(cmd("CREATE_YCBCR", matrix, NV12, W["YCBCR_709"], 0, 0, 0, 1), cmd("CREATE_SAMPLER", plain, 0, 2, 0))
looks = [s.new(), s.new()]
for look, always in zip(looks, (matrix, 0)):
    d.good(cmd("CREATE_LAYOUT", look, 8, W["IN_VERTEX"], 0, 2, always, W["TYPE_STORAGE"] | W["IN_VERTEX"] << 32, W["TYPE_IMAGE_AND_SAMPLER"] | 1 << 16 | W["IN_FRAGMENT"] << 32))
by_matrix, by_hand = (s.graphics(look, quad_vertex, pushed_fragment, BGRA) for look in looks)
look_at = lambda pipeline, image, plane, sampler: [*cmd("BIND_PIPELINE", pipeline), *cmd("PUSH_DESCRIPTORS", 1, 1 | W["TYPE_IMAGE_AND_SAMPLER"] << 32, image, plane, 0, sampler)]
for right in look_at(by_matrix, video, 0, matrix), look_at(by_hand, video, 1, plain), look_at(by_hand, video, 2, plain), look_at(by_hand, t["picture"], 0, plain):
    d.good(right, frame=True)
# An image and a sampler that are pushed apart, as WGSL has them
apart = s.new()
d.good(cmd("CREATE_LAYOUT", apart, 8, W["IN_VERTEX"], 0, 3, 0, *(W[f"TYPE_{of}"] | i << 16 | W[f"IN_{where}"] << 32 for i, (of, where) in enumerate([("STORAGE", "VERTEX"), ("SAMPLED_IMAGE", "FRAGMENT"), ("SAMPLER", "FRAGMENT")]))))
by_parts = s.graphics(apart, quad_vertex, colour_fragment, BGRA)
parts = lambda image, plane, sampler: [*cmd("BIND_PIPELINE", by_parts), *cmd("PUSH_DESCRIPTORS", 2, 1 | W["TYPE_SAMPLED_IMAGE"] << 32, image, plane, 0, 0, 2 | W["TYPE_SAMPLER"] << 32, sampler, 0, 0, 0)]
d.good(parts(t["picture"], 0, plain), frame=True)
d.good(parts(video, 2, plain), frame=True)
wrong: list[tuple[str, list[int]]] = [
    ("bad handle", cmd("DESTROY", handle(9999))), ("bad handle", cmd("DESTROY", handle(1, 2))), ("bad handle", cmd("DESTROY", handle(70000))), ("bad handle", cmd("DESTROY", 0)),
    ("bad handle", cmd("CREATE_SAMPLER", handle(1), 0, 0, 0)), ("bad handle", cmd("CREATE_SAMPLER", handle(65536), 0, 0, 0)), ("bad handle", cmd("CREATE_SAMPLER", handle(500, 0), 0, 0, 0)),
    ("of kind", cmd("COPY_BUFFER", t["target"], 0, t["back"], 0, 16)), ("still need", cmd("DESTROY", t["layout"])), ("no sampler".replace("no ", "such "), cmd("CREATE_SAMPLER", handle(500), 2, 0, 0)),
    ("no buffer of", cmd("CREATE_BUFFER", handle(500), 0, 32, REPLY)), ("no buffer of", cmd("CREATE_BUFFER", handle(500), 64, 1 << 20, REPLY)), ("no buffer of", cmd("CREATE_BUFFER", handle(500), 64, 0, REPLY)),
    ("no place for", cmd("CREATE_BUFFER", handle(500), 64, 32, REPLY + 4)), ("no place for", cmd("CREATE_BUFFER", handle(500), 64, 32, STAGING - 24)), ("no place for", cmd("CREATE_BUFFER", handle(500), 64, 32, -8)),
    ("no image of", cmd("CREATE_IMAGE", handle(500), BGRA, 0, 8, 1, 4, 0, REPLY)), ("no image of", cmd("CREATE_IMAGE", handle(500), BGRA, 1 << 20, 8, 1, 4, 0, REPLY)),
    ("no image of", cmd("CREATE_IMAGE", handle(500), 999, 8, 8, 1, 4, 0, REPLY)), ("levels", cmd("CREATE_IMAGE", handle(500), BGRA, 8, 8, 5, 4, 0, REPLY)),
    ("no second format", cmd("CREATE_IMAGE", handle(500), BGRA, 8, 8, 1, 4, 9, REPLY)), ("no image for", cmd("CREATE_IMAGE", handle(500), D32, 8, 8, 1, 16, 0, REPLY)),
    ("no memory".replace("no ", "of "), cmd("ALLOC_MEMORY", handle(500), 0, 0, 0, 0)), ("bytes of memory", cmd("ALLOC_MEMORY", handle(500), 64, 32, 0, 0)), ("needs none", cmd("ALLOC_MEMORY", handle(500), 64, 0, t["layout"], 0)),
    ("memory already", cmd("BIND_BUFFER", t["quads"], handle(2), 0)), ("fields", cmd("CREATE_LAYOUT", handle(500), 0, 0, 0, 2, 0, 1)), ("push constants", cmd("CREATE_LAYOUT", handle(500), 260, 1, 0, 0, 0)),
    ("push constants", cmd("CREATE_LAYOUT", handle(500), 6, 1, 0, 0, 0)), ("no such binding", cmd("CREATE_LAYOUT", handle(500), 0, 0, 0, 1, 0, 7 | 1 << 32)),
    ("no such binding", cmd("CREATE_LAYOUT", handle(500), 0, 0, 0, 2, 0, 1 | 1 << 32, 2 | 1 << 32)), ("no shader", cmd("CREATE_COMPUTE", handle(500), t["layout"], STAGING + 100000, 64, REPLY)),
    ("shared memory", cmd("CREATE_COMPUTE", handle(500), t["layout"], SHM - 16, 64, REPLY)), ("shared memory", cmd("CREATE_COMPUTE", handle(500), t["layout"], 0, 64, REPLY)),
    ("no place", cmd("TABLE_IMAGE", 4095, t["picture"], 2)), ("to be sampled", cmd("TABLE_IMAGE", 1, t["target"], 1)), ("no place", cmd("TABLE_SAMPLER", 4, t["sampler"], 1)),
    ("of this buffer", cmd("FRAME_BUFFER", 0, t["quads"], 0, 64)), ("no binding", cmd("FRAME_BUFFER", 4, t["quads"], 0, 64)), ("of this buffer", cmd("FRAME_BUFFER", 1, t["quads"], 4000, 128)),
    ("of this buffer", cmd("READ_MEMORY", t["back"], 0, WIDTH * HEIGHT * 4 + 1, STAGING)), ("shared memory", cmd("READ_MEMORY", t["back"], 0, 64, SHM - 63)), ("of this buffer", cmd("READ_MEMORY", t["back"], -1, 64, STAGING)),
    ("CPU can't copy", cmd("UPLOAD_HOST", t["picture"], 0, 0, 8, 8, STAGING, 8, 0, W["LAYOUT_READ_ONLY"])), ("no such command", [W["OP_CREATE_BUFFER"] + 0x700 | 4 << 32, 0]), ("no such command", [0x1FF | 2 << 32]),
    ("its size", [W["OP_DESTROY"] | 1 << 32, t["layout"]]), ("its size", [W["OP_DESTROY"] | 400 << 32, t["layout"]]), ("its size", [W["OP_DESTROY"] | 1 << 16 | 4 << 32, t["layout"]]),
    ("fields instead", cmd("DESTROY", t["two"], 0)), ("only in a rendering", cmd("END_RENDERING")), ("only in a rendering", cmd("DRAW", 4, 1, 0, 0)), ("only in a rendering", cmd("VIEWPORT", *[1] * 8)),
    ("no pipeline", cmd("DISPATCH", 1, 1, 1)), ("no pipeline", cmd("PUSH_CONSTANTS", 0, 4, 0)), ("no pipeline", cmd("BIND_FRAME", 0)), ("no pipeline", cmd("PUSH_DESCRIPTORS", 1, 0, 0, 0, 0, 0)),
    ("levels", cmd("BARRIERS", 1, 0, *image_barrier(t["target"], NOTHING, DRAWN, 2))), ("no such stages", cmd("BARRIERS", 1, 0, *image_barrier(t["target"], NOTHING, (1 << 40, 0, 1)))),
    ("says nothing", cmd("BARRIERS", 1, 0, *image_barrier(t["target"], NOTHING, (1024, 256, 0)))), ("no such layout", cmd("BARRIERS", 1, 0, *image_barrier(t["target"], NOTHING, (0, 0, W["LAYOUT_PRESENT"])))),
    ("fields", cmd("BARRIERS", 2, 0, *image_barrier(t["target"], NOTHING, DRAWN))), ("not in the image", cmd("BEGIN_RENDERING", 1, 0, WIDTH, HEIGHT, 1, 0, 0, 0, t["target"], 0, 0, 0)),
    ("nothing to do", cmd("BEGIN_RENDERING", 0, 0, WIDTH, HEIGHT, 1, 0, 0, 0, t["target"], 3, 0, 0)), ("not one for", cmd("BEGIN_RENDERING", 0, 0, 8, 8, 1, 0, 0, 0, t["picture"], 0, 0, 0)),
    ("still open", cmd("BEGIN_RENDERING", 0, 0, WIDTH, HEIGHT, 1, 0, 0, 0, t["target"], 0, 0, 0)), ("no 17 bytes", cmd("COPY_BUFFER", t["texels"], 4080, t["back"], 0, 17)),
    ("not in the image", cmd("COPY_FROM_IMAGE", t["target"], 0, 1, 0, WIDTH, HEIGHT, t["back"], 0, WIDTH)), ("not in the image", cmd("COPY_FROM_IMAGE", t["target"], 1, 0, 0, 8, 8, t["back"], 0, WIDTH)),
    ("pixels at", cmd("COPY_FROM_IMAGE", t["target"], 0, 0, 0, WIDTH, HEIGHT, t["back"], 0, WIDTH - 1)), ("pixels at", cmd("COPY_FROM_IMAGE", t["target"], 0, 0, 0, 8, 8, t["back"], 2, WIDTH)),
    ("of a buffer of", cmd("COPY_FROM_IMAGE", t["target"], 0, 0, 0, WIDTH, HEIGHT, t["back"], 4, WIDTH)), ("don't go there", cmd("COPY_IMAGE", t["target"], 0, 0, t["picture"], 0, 0, 4, 4)),
    ("shared memory", cmd("STAGE", SHM - 8, 16, t["quads"], 0)), ("shared memory", cmd("STAGE", 0, 16, t["quads"], 0)), ("of a buffer of", cmd("STAGE", STAGING, 16, t["quads"], 4090)), ("no time", cmd("TIMESTAMP", 64)), ("no viewport", [*cmd("BEGIN_RENDERING", 0, 0, WIDTH, HEIGHT, 1, t["depth"], 1, 0, t["target"], 0, 0, 0), *cmd("BIND_PIPELINE", t["solid"]),
                                                *cmd("PUSH_DESCRIPTORS", 1, W["TYPE_STORAGE"] << 32, t["quads"], 0, 4096, 0), *cmd("DRAW", 4, 1, 0, 0)]),
    ("0 times", cmd("READ_TIMES", 0, REPLY)),
    *(("no way to look", look_at(*look)) for look in [(by_matrix, video, 1, matrix), (by_matrix, video, 0, plain), (by_hand, video, 0, plain), (by_hand, video, 3, plain), (by_hand, video, 0, matrix), (by_hand, t["picture"], 1, plain),
                                                      (by_hand, t["picture"], 0, matrix), (by_matrix, t["picture"], 0, matrix)]),
    ("come with its image", parts(t["picture"], 0, matrix)), ("of kind 2, not 3", parts(t["picture"], 0, t["picture"])), ("no way to look", parts(video, 0, plain)),
    ("a plane at a time", cmd("COPY_TO_IMAGE", t["texels"], 0, 16, video, 0, 0, 0, 16, 8)), ("not in plane", cmd("COPY_TO_PLANE", t["texels"], 0, 16, video, 0, 0, 0, 16, 8)),
    ("not in plane", cmd("COPY_TO_PLANE", t["texels"], 0, 16, video, 2, 0, 0, 16, 4)), ("not in plane", cmd("COPY_TO_PLANE", t["texels"], 0, 16, video, 1, 0, 1, 16, 8)), ("not in plane", cmd("COPY_TO_PLANE", t["texels"], 0, 8, t["picture"], 1, 0, 0, 8, 8)),
    ("pixels at", cmd("COPY_TO_PLANE", t["texels"], 2, 16, video, 1, 0, 0, 16, 8)), ("to be sampled", cmd("TABLE_IMAGE", 1, video, 1)), ("with planes", cmd("CREATE_IMAGE", handle(500), NV12, 15, 8, 1, 4, 0, REPLY)),
    ("with planes", cmd("CREATE_IMAGE", handle(500), NV12, 16, 8, 1, 16, 0, REPLY)), ("no such matrix", cmd("CREATE_YCBCR", handle(500), BGRA, 2, 0, 0, 0, 0)), ("no such matrix", cmd("CREATE_YCBCR", handle(500), NV12, 5, 0, 0, 0, 0)), ("no fault", [W["OP_FAULT"] | 2 << 32]),
]
wrong[wrong.index(next(w for w in wrong if w[0] == "don't go there"))] = "not one for", cmd("COPY_IMAGE", t["target"], 0, 0, t["quads"] and t["depth"], 0, 0, 4, 4)
before, after = cmd("DESTROY", t["two"]), cmd("CREATE_SAMPLER", handle(600), 1, 1, 1)
others = []
for why, one in wrong:
    try:
        d.batch(before, after, one, frame=True)
        others.append((why, one))
    except Refused as r:
        if not (why in str(r) and f"command { {'still open': 3, 'no viewport': 5, 'no way to look': 3, 'come with its image': 3, 'of kind 2, not 3': 3}.get(why, 2)} " in str(r)):
            others.append((why, str(r)))
assert not others, others
for why, call in [("no such call", lambda: d.call(4)), ("not in their place", lambda: d.call(1, 5)), ("whole words", lambda: d.call(1, b"1234567", 0)), ("is at", lambda: d.call(1, b"", 1)),
                  ("needs a value", lambda: d.batch(cmd("TIMESTAMP", 0))), ("ever reach", lambda: d.call(2, d.value + 1)), ("a device already", lambda: d.call(0, VULKAN_1_4, b"", REPLY)),
                  ("no such value", lambda: d.call(1, b"", -1))]:
    try:
        call()
        raise AssertionError(f"not refused: {why}")
    except Refused as r:
        assert why in str(r), (why, str(r))

# All is as it was: the handle that every one of these calls would have destroyed first is still there, and the picture the same
d.good(*frame, frame=True)
again = s.read(things["back"], WIDTH * HEIGHT * 4)
assert all(abs(a - b) <= 1 for a, b in zip(again, expected(things["texel_data"])))
d.good(before, after)
d.good(cmd("COUNTERS", REPLY))
assert d.words(REPLY, 2) == [0, 0], d.said()

# --- Failures that are no refusals: what was done before them stays, and nothing behind them is done
r = d.batch(cmd("CREATE_BUFFER", handle(700), 1 << 60, 32, REPLY), cmd("DESTROY", handle(600)))
assert failure(r) == (0, "OUT_OF_MEMORY"), failure(r)
r = d.batch(cmd("CREATE_BUFFER", handle(700), 64, 32, REPLY), cmd("ALLOC_MEMORY", handle(701), 1 << 50, 0, 0, 0), cmd("DESTROY", handle(600)))
assert failure(r) == (1, "OUT_OF_MEMORY"), failure(r)
r = d.batch(cmd("CREATE_BUFFER", handle(701), 1 << 16, 32, REPLY), cmd("ALLOC_MEMORY", handle(702), 1 << 12, s.visible, 0, 0), cmd("BIND_BUFFER", handle(701), handle(702), 0), cmd("DESTROY", handle(600)))
assert failure(r) == (2, "OTHER"), failure(r)
d.good(cmd("DESTROY", handle(701)), cmd("DESTROY", handle(702)), cmd("DESTROY", handle(700)), cmd("DESTROY", handle(600)))
try:
    d.good(cmd("CREATE_SAMPLER", handle(600), 0, 0, 0))
    raise AssertionError("an old generation came back")
except Refused as r:
    assert "had 1 last" in str(r)
d.good(cmd("CREATE_SAMPLER", handle(600, 2), 0, 0, 0))
code, said = d.close()
assert code == 0 and "AddressSanitizer" not in said, said


# --- Frames that are changed at random. Whatever is done to one, the driver goes on; what a shader reads is not for the driver to
# know, so these are robust, and none looks into the table of images by a number that may be spoiled.
def spoiled(seed: int) -> tuple[int, int]:
    rng = random.Random(seed)
    s = Scene(VULKAN_1_4, validation=False, robust=True)
    d = s.d
    frame, things = draw(s)
    frame = [cmd("BIND_PIPELINE", things["over"]) if c == cmd("BIND_PIPELINE", things["image"]) else c for c in frame]
    d.good(*frame, frame=True)
    first = s.read(things["back"], WIDTH * HEIGHT * 4)
    nice = [0, 1, 2, 3, 4, 8, 16, 31, 32, 33, 64, 255, 256, 4095, 4096, 65535, 65536, 2**31, 2**32 - 1, 2**32, 2**40, 2**62, -1, -2**63, STAGING, SHM, REPLY] + [v for v in things.values() if isinstance(v, int)]
    done = refused = 0
    for _ in range(300):
        commands = [list(c) for c in frame]
        for _ in range(rng.choice([1, 1, 1, 2, 3])):
            c, what = rng.choice(commands), rng.random()
            if what < .1:
                commands.remove(c)
            elif what < .2:
                commands.insert(rng.randrange(len(commands)), list(c))
            elif what < .3:
                i, k = rng.randrange(len(commands)), rng.randrange(len(commands))
                commands[i], commands[k] = commands[k], commands[i]
            else:
                i = rng.randrange(len(c))
                c[i] = rng.choice([rng.choice(nice), c[i] + rng.choice([-4, -1, 1, 4, 8]), rng.getrandbits(64)])
        for c in commands:          # so many instances that nobody can wait for them are no mistake
            if c[0] & 65535 == W["OP_DRAW"]:
                c[1:] = [v % 60000 if 0 <= v < 2**32 else v for v in c[1:]]
        try:
            r = d.batch(*commands, frame=True)
            assert r >= 0 or failure(r)[1] == "TIMEOUT", (failure(r), d.said())
            d.finish()
            done += 1
        except Refused:
            refused += 1
    d.good(*frame, frame=True)
    assert s.read(things["back"], WIDTH * HEIGHT * 4) == first
    code, said = d.close()
    assert code == 0 and "Sanitizer" not in said and "runtime error" not in said, said
    return done, refused


counts = spread(spoiled, list(range(4)), 4)
done, refused = sum(c[0] for c in counts), sum(c[1] for c in counts)
assert done > 100 and refused > 600, (done, refused)

# --- Starting it
try:
    Driver(path, interface=[INTERFACE[0].replace("int64(int64,", "int64(int32,"), *INTERFACE[1:]])
    raise AssertionError("another interface was taken")
except Died as dead:
    assert "interface hash mismatch" in str(dead)
for block, why in [({"LD_PRELOAD": "x"}, "not for the driver"), ({"NPKVK_GEN_SEED": "x"}, "no number")]:
    try:
        Driver(path, block)
        raise AssertionError(f"{block} was taken")
    except Refused as r:
        assert why in str(r), str(r)
for env, why in [({"NPKVK_LIBVULKAN": "/nowhere/libvulkan.so.1"}, "no Vulkan"), ({"VK_DRIVER_FILES": "/nowhere.json"}, "")]:
    none = Driver(path, env)
    assert failure(none.started) == (0, "UNSUPPORTED") and why in none.said(), none.said()
    assert none.close()[0] == 0
seeded = Driver(path, environment(False, NPKVK_GEN_SEED="7"))
# A driver that crashes is gone at once, instead of after its memory has been written down somewhere
core = lambda d: re.search(r"Max core file size +(\S+)", Path(f"/proc/{d.process.pid}/limits").read_text())[1]
assert core(seeded) in "01"
try:
    seeded.batch(cmd("CREATE_SAMPLER", handle(1, 6), 0, 0, 0))
    raise AssertionError("a generation from before was taken")
except Refused:
    seeded.good(cmd("CREATE_SAMPLER", handle(1, 7), 0, 0, 0))
assert seeded.close()[0] == 0

print(f"WP-05 PASS: the driver draws, computes and copies on lavapipe as Vulkan 1.4 and 1.3 without a word from the validation layer; {len(wrong) + 8} calls with one wrong command are refused, and nothing of them is done; "
      f"of {done + refused} frames that are changed at random {refused} are refused, and the driver survives all")
