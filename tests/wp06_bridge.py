#!/usr/bin/env python3
"""WP-06, WP-07, WP-28 (AT-VK-02, 05, 07 and a part of 24): the driver from Nitpick's side. It is started, says what the device can do, and leaves nothing behind when it goes, whether it is asked to or
crashes, hangs, spoils the ring, loses its device or answers nonsense. What it says is only believed where Vulkan allows it; reading it is proven to be safe for whatever stands there."""

from pathlib import Path
import random
import struct

from suite import Program
from vulkan import CODES, VULKAN_1_3, VULKAN_1_4, W, Driver, build, environment, failure

program = Program(Path(__file__).with_suffix(".npk"))
driver = build("--fault-inject")

# --- What a device can be like
d = Driver(driver, environment(False))
real = d.caps
d.close()
KEYS = ("api_version vendor device driver_id driver_version name_len max_push_const_bytes buf_img_granularity non_coherent_atom max_image_side max_workgroup_invocations min_uniform_align min_storage_align "
        "max_bindless_images device_bytes memory_types timestamp_bits timestamp_ns_1024 is_cpu_device dual_src_blend validation").split()
N, T, F = W["CAPS_NUMBERS"], W["CAPS_TYPES"], W["CAPS_FLAGS"]


def allowed(w: list[int], asked: int) -> bool:
    power = lambda v, most: v > 0 and v & v - 1 == 0 and v <= most
    if len(w) != W["CAPS_WORDS"]:
        return False
    types = w[N + 9]
    return (w[0] == W["CAPS_MAGIC"] and VULKAN_1_3 <= w[1] <= asked and all(0 <= v < 2**32 for v in w[2:5]) and 0 <= w[5] < 2**31 and 0 <= w[8] <= 64
            and 128 <= w[N] <= 256 and w[N] % 4 == 0 and power(w[N + 1], 131072) and power(w[N + 2], 256) and 4096 <= w[N + 3] <= 1 << 20 and 128 <= w[N + 4] <= 1 << 20
            and power(w[N + 5], 256) and power(w[N + 6], 256) and 1 <= w[N + 7] <= 4096 and 0 <= w[N + 8] <= 1 << 60 and 1 <= types <= 32
            and all(0 <= f <= (65535 if i < types else 0) for i, f in enumerate(w[T:T + 32])) and any(f & 6 == 6 for f in w[T:T + 32]) and any(f & 1 for f in w[T:T + 32])
            and (w[T + 32] == 0 or 36 <= w[T + 32] <= 64) and 0 <= w[T + 33] <= 1 << 40 and all(v in (0, 1) for v in w[F:F + 16]))


rng = random.Random(61)
words = [(real, VULKAN_1_4), (real, VULKAN_1_3), (real[:-1], VULKAN_1_4), ([], VULKAN_1_4)]
for at in range(W["CAPS_WORDS"]):
    for v in 0, 1, 2, -1, 3, 64, 65, 127, 128, 255, 256, 257, 4095, 4096, 65536, 1 << 20, 1 << 31, 1 << 32, 1 << 60, -(1 << 63), (1 << 63) - 1, real[at] + 1, real[at] - 1, 2 * real[at] % 2**62, rng.getrandbits(63):
        words.append(([*real[:at], v, *real[at + 1:]], VULKAN_1_4))
cases = [(1, asked, struct.pack(f"<{len(w)}q", *w)) for w, asked in words]
taken = 0
for (w, asked), (good, *_, data) in zip(words, program.batch([], cases, both=True)):
    assert good == allowed(w, asked), (w, asked, good)
    if good:
        taken += 1
        c = dict(zip(KEYS, struct.unpack_from("<21q", data)))
        assert [c[k] for k in ("api_version", "driver_version", "vendor", "device", "driver_id", "name_len")] == w[1:6] + [w[8]]
        assert [c[k] for k in KEYS[6:16]] == [min(v, 65535) if i == 3 else v for i, v in enumerate(w[N:N + 10])] and [c["timestamp_bits"], c["timestamp_ns_1024"]] == w[T + 32:T + 34]
        assert [c["is_cpu_device"], c["dual_src_blend"], c["validation"]] == [w[F], w[F + 3], w[F + 15]] and data[168:184] == struct.pack("<2q", *w[6:8])
        name = struct.pack("<8q", *w[W["CAPS_NAME"]:][:8])[:w[8]]
        assert data[184:] == bytes(b if b >= 32 and b != 127 else 63 for b in name)

# --- What a call gives back
ends = [0, 1, 2**62, -1, -255, -256, -257, -258, -264, -265, -513, -(131072 << 8 | 7), -(131073 << 8 | 7), -(1 << 63), *(-(rng.randrange(1, 140000) << 8 | rng.randrange(12)) for _ in range(500))]
for word, (value, code, command, _, _) in zip(ends, program.batch([], [(2, w, b"") for w in ends], both=True)):
    if word >= 0:
        assert (value, code) == (word, 0)
    else:
        n, c = divmod(-word, 256)
        want = (c, n - 1) if c in CODES and n >= 1 and -word <= 1 << 25 else (-1, -1)
        assert (code, command) == want, (word, code, command)

# --- What a driver has said before it was lost
said = b"""old line
npkvk fault: the device is lost at command 12 (0x20b)
npkvk fault: something of the vendor
npkvk address: type=2 address=0xdeadbeef000 precision=0x1000
npkvk address: type=9 address=0x1 precision=0x1
npkvk address: type=1 address=0x1 precision=
npkvk vendor: code=0xff data=0x1 text \x1b[31m\xff
"""
[(command, op, addresses, vendors, text)] = program.batch([], [(3, 3, said)], both=True)
assert (command, op, addresses, vendors) == (12, 0x20B, 1, 1) and text.startswith(b"the device is lost at command 12 (0x20b)\n  writing at 0xdeadbeef000, give or take 0x1000\n  vendor: 0xff, 0x1\nold line\n")
assert b"text ?[31m?\n" in text and not any(b < 32 and b != 10 or b > 126 for b in text)
noise = [(3, 1, bytes(rng.choice(said) if rng.random() < .97 else rng.randrange(256) for _ in range(rng.randrange(400)))) for _ in range(300)]
noise += [(3, 2, b"".join(rng.choice(said.splitlines(True))[:rng.randrange(90)] for _ in range(rng.randrange(300)))) for _ in range(300)]
for (_, _, data), (*_, addresses, vendors, text) in zip(noise, program.batch([], noise, both=True)):
    assert addresses <= 8 and vendors <= 8 and text.isascii() and len(text) < 6000

# --- Places in the shared memory: none lies in another, or in another part
cases = [[(rng.choice([0, 0, 1, 4, 16, 64, 256, 512, -1]), rng.choice([1, 7, 96, 100, 4096, 8000, 8193, 65536, 1 << 20, 1 << 25, -1, 1 << 62])) for _ in range(60)] for _ in range(200)]
for asked, (*_, data) in zip(cases, program.batch([], [(4, struct.pack("<120q", *(v for a in asked for v in a))) for asked in cases], both=True)):
    ends = {True: W["CMD_AREA_BYTES"], False: W["STAGING_AT"]}
    for (kind, size), at in zip(asked, struct.unpack(f"<{len(data) // 8}q", data)):
        reply = kind == 0
        most = W["STAGING_AT"] if reply else W["SHM_BYTES"]
        align = 8 if reply else kind
        if at < 0:
            begin = ends[reply] if reply else ends[reply] + align - 1 & -align
            assert size < 0 or kind not in (0, 1, 4, 16, 64, 256) or begin + size * (8 if reply else 1) > most, (kind, size, at)
        else:
            assert at >= ends[reply] and at % align == 0 and size >= 0
            ends[reply] = at + size * (8 if reply else 1)
            assert ends[reply] <= most


# --- With the driver: the scenarios of the test program, all in one process, so that it can count what is left behind
def live(scenarios: str, version: str = "4", level: str = "O2", path: Path = driver, **more: str) -> list[str]:
    env = environment(False, **more)
    out = program.run(path, version, scenarios, *(w for kv in env.items() for w in kv), level=level).decode()
    lines = out.splitlines()
    assert lines[-1] == "open files: 0 more, shared memory: 0 more", out
    return lines[:-1]


FRAME = ["llvmpipe", "a frame: ", "its end: 1 0 -1"]
GONE = ["then: EVkContextLost", "and: EVkContextLost", "health 0"]
WANTED = [
    ["counters: 1 0 -1", "0 errors, 0 warnings, 2 sets", "health 1", "sealed 1", "round trips 3"],
    ["a crash: EDriverFault", *GONE, "the driver has crashed"],
    ["a hang: EDriverDeadline", *GONE, "the driver gave no answer"],
    ["a spoiled ring: 1 0 -1", "the next call: EDriverProtocol", *GONE, "the driver answered nonsense"],
    ["a lost device: EVkDeviceLost", *GONE, "the device is lost at command 0 (0x4f0)", "npkvk fault: the device is lost at command 0 (0x04f0)"],
    ["a value beyond the last: EDriverProtocol", *GONE, "the driver answered nonsense"],
    ["a command that there is: 0 1 1", "no code: EDriverProtocol", *GONE, "the driver answered nonsense"],
    ["a bad handle: EDriverError", *GONE, "the driver refused a command", "npkvk: command 0 (0x010a) is refused: bad handle 1/0"],
    ["a command that there isn't: EDriverProtocol", *GONE, "the driver answered nonsense"],
    ["no file: EDriverDeadline", "five files: EDriverProtocol"],
]
for level in "O0", "O2":
    lines = live("".join(map(str, range(10))), level=level)
    for want in WANTED:
        for start in [*FRAME, *want, "a process afterwards 0"]:
            assert lines and lines[0].startswith(start), (start, lines[:4])
            lines.pop(0)
    assert not lines, lines
assert live("0", version="3")[0].endswith("Vulkan 1.3, room for 4096 images")
assert live("0", VK_DRIVER_FILES="/nowhere.json") == ["no driver: EVkUnsupported"] and live("0", NPKVK_LIBVULKAN="/nowhere.so") == ["no driver: EVkUnsupported"]
assert live("0", LD_PRELOAD="x") == ["no driver: EDriverError"] and live("00", path=Path("/bin/true")) == ["no driver: EDriverSpawn"] * 2

program.prove("proof_answers", "proof_fault", "proof_text", "proof_places", domains="interval")
print(f"WP-06 PASS: of {len(words)} descriptions of a device {taken} are believed, all others can't be true; a driver that crashes, hangs, spoils the ring, loses its device or answers nonsense is found out, and "
      "no file or memory of it is left")
