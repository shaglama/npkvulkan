#!/usr/bin/env python3
"""WP-23 to 25, 21, 22 (AT-VK-05, 16, 18 to 24): a program that draws with the library, as a renderer would, on lavapipe and under the validation layer, which has nothing to say to any of it. The scene is
what a formula gives, the same for programs at -O0 and -O2 and with Vulkan 1.3; thousands of uploads and things that come and go leave nothing behind; windows and images for others show what was drawn;
and after a driver has crashed, hung, lost its device or lied in one of fourteen ways every call fails, and a new context draws the same picture again."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import tempfile

from suite import CACHE, Program                    # first: it knows where numpy is
import numpy as np
from vulkan import build, environment
from x11 import Client, Server

program = Program(Path(__file__).with_suffix(".npk"))
driver, faulty = build(), build("--fault-inject")
QUIET = "0 errors, 0 warnings, 2 sets"
WIDTH, HEIGHT = 1280, 720


def arguments(path: Path, mode: str, number: int = 0, version: int = 4, seed: int = 1, cache: str = "", validation: bool = True, **env: str) -> list[str]:
    return [str(a) for a in (path, mode, number, seed, version, cache, *(w for kv in environment(validation, **env).items() for w in kv))]


def run(mode: str, number: int = 0, path: Path = driver, level: str = "O2", **more) -> bytes:
    return program.run(*arguments(path, mode, number, **more), level=level)


# --- The scene by its formula
def scene() -> np.ndarray:
    encode = lambda v: np.where(v <= 0.0031308, 12.92 * v, 1.055 * np.maximum(v, 0) ** (1 / 2.4) - 0.055)
    decode = lambda v: np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)
    p = np.zeros((HEIGHT, WIDTH, 4))
    p[:] = (0.125, 0.25, 0.5, 1)
    depth = np.zeros((HEIGHT, WIDTH), int)
    ys, xs = np.mgrid[0:HEIGHT, 0:WIDTH] + 0.5
    part = lambda x, y, w, h: (slice(y, min(y + h, HEIGHT)), slice(x, min(x + w, WIDTH)))
    for i in range(300):
        at = part(i * 131 % 1200, i * 67 % 680, 30 + i % 50, 20 + i % 37)
        front = 1000 - i >= depth[at]
        p[at][front] = (i * 37 % 256 / 256, i * 91 % 256 / 256, i * 53 % 256 / 256, 1)
        depth[at] = np.maximum(depth[at], 1000 - i)
    p = np.round(p * 255) / 255
    for i in range(40):
        at = part(i * 29 % 1100, i * 97 % 600, 100, 60)
        p[at] = np.round((np.array([(i & 1) / 2, (i >> 1 & 1) / 2, (i >> 2 & 1) / 2, 0.5]) + p[at] / 2) * 255) / 255
    t = np.arange(64)
    texture = np.stack([((t[None] >> 3 ^ t[:, None] >> 3) & 1) * 200, np.broadcast_to(4 * t[:, None], (64, 64)), np.broadcast_to(4 * t[None], (64, 64)), np.full((64, 64), 255)], -1) / 255
    for x, y, w, h, linear in (100, 500, 64, 64, 0), (200, 500, 192, 192, 0), (420, 500, 256, 192, 1):
        at = part(x, y, w, h)
        u, v = (xs[at] - x) / w * 64, (ys[at] - y) / h * 64
        if linear:
            u, v = u - 0.5, v - 0.5
            a, b = np.floor(u).astype(int), np.floor(v).astype(int)
            c = lambda i, k: texture[np.clip(k, 0, 63), np.clip(i, 0, 63)]
            fu, fv = (u - a)[..., None], (v - b)[..., None]
            p[at] = (c(a, b) * (1 - fu) + c(a + 1, b) * fu) * (1 - fv) + (c(a, b + 1) * (1 - fu) + c(a + 1, b + 1) * fu) * fv
        else:
            p[at] = texture[v.astype(int), u.astype(int)]
    p[part(700, 500, 32, 32)] = np.stack([np.full((32, 32), 80), *np.mgrid[0:32, 0:32], np.full((32, 32), 255)], -1) / 255              # at half its size: the picture's second level
    p = np.round(p * 255) / 255
    for i in range(3):
        at = part(800, 480 + 50 * i, 256, 40)
        k = ((xs[at] - 800) / 256)[..., None]
        p[at] = np.append(np.eye(3)[i], 1) * k + np.concatenate([decode(p[at][..., :3]), p[at][..., 3:]], -1) * (1 - k)
        p[at] = np.round(np.concatenate([encode(p[at][..., :3]), p[at][..., 3:]], -1) * 255) / 255
    layer = np.zeros((64, 128, 4))
    layer[:] = (0.5, 0, 0, 0.5)
    layer = np.round(layer * 255) / 255
    layer[16:48, 32:96] = (0, 1, 0, 1)
    at = part(1100, 600, 128, 64)
    p[at] = layer / 2 + p[at] * (1 - layer[..., 3:] / 2)
    return p[..., [2, 1, 0, 3]] * 255


# --- The picture (AT-VK-05, AT-VK-22, AT-VK-23)
want = scene()
pictures = []
for level, version in ("O0", 4), ("O2", 4), ("O2", 3):
    out = run("golden", level=level, version=version)
    said, _, data = out.partition(b"\n")
    assert said.decode().startswith(QUIET) and len(data) == WIDTH * HEIGHT * 4, out[:2000]
    pictures.append(data)
assert pictures[0] == pictures[1], "-O0 and -O2 give other pictures"
for data in pictures[1:]:
    off = np.abs(np.frombuffer(data, np.uint8).reshape(HEIGHT, WIDTH, 4) - want).max(-1)
    assert off.max() <= 2.01 and (off > 1.01).mean() < 0.01, (off.max(), (off > 1.01).mean(), np.argwhere(off > 2.01)[:5])

# --- Bytes that go there and come back, and what comes and goes (AT-VK-18)
jobs = [("uploads", n) for n in range(8)] + [("sums", 0), ("helpers", 0), ("helpers", 1)] + [("churn", n) for n in range(16)]
with ThreadPoolExecutor(6) as pool:
    answers = list(pool.map(lambda j: run(*j, level="O0" if j[1] == 0 else "O2").decode().splitlines(), jobs))
for (mode, _), lines in zip(jobs, answers):
    first = {"uploads": "true compared", "sums": "3000000 sums", "helpers": "8 counts", "churn": "Presented: 0 things more there than here, highest true, places true, memories true"}[mode]
    assert lines[0] == first and lines[1].startswith(QUIET) and len(lines) == 2, (mode, lines)


# --- Pictures of video (AT-VK-25), by the formulas of ITU-R BT.601, BT.709 and BT.2020
def video(n: int) -> np.ndarray:
    """The picture number n of the program's row of them, from the numbers of its planes"""
    deep, linear = n & 1, n >= 12
    full = bool(n & 2) and not linear
    kr, kb = [(0.299, 0.114), (0.2126, 0.0722), (0.2627, 0.0593)][(0 if n >= 20 else 1) if linear else n // 4]
    y, x = np.mgrid[0:64, 0:64]
    luma = (x * 4 + y) % 256 if full else 16 + (x * 7 + y * 3) % 220
    cy, cx = np.mgrid[0:32, 0:32]
    planes = []
    for odd in 0, 1:
        k = cx * (4 + 3 * odd) + cy * 2 if linear else cx + cy * 5 + odd * 40
        planes.append(16 + k % 225 if linear else (k * 9 % 256 if full else 16 + k * 9 % 225))
    times, most = (4, 1023) if deep else (1, 255)
    if linear:
        # Where a pixel is among the samples, which are clamped at the edges
        at = lambda v, between: np.clip((v - 0.5) / 2 if between else v / 2, 0, 31)
        u, v = at(np.arange(64), n & 2), at(np.arange(64), n & 4)
        across = [np.stack([np.interp(u, np.arange(32), r) for r in p]) for p in planes]
        rows = [np.stack([np.interp(v, np.arange(32), c) for c in p.T], -1) for p in across]
    else:
        # A sample lies on every second pixel, and one between two of them takes the next
        rows = [p[np.minimum((y + 1) // 2, 31), np.minimum((x + 1) // 2, 31)] for p in planes]
    if full:
        a, (cb, cr) = luma * times / most, [(p * times - 128 * times) / most for p in rows]
    else:
        a, (cb, cr) = (luma - 16) / 219, [(p - 128) / 224 for p in rows]
    r, b = a + 2 * (1 - kr) * cr, a + 2 * (1 - kb) * cb
    g = (a - kr * r - kb * b) / (1 - kr - kb)
    return np.round(np.clip(np.stack([b, g, r], -1), 0, 1) * 255)


out = run("video")
shots = np.frombuffer(out[:28 * 32768], np.uint8).reshape(28, 64, 128, 4)[..., :3]
assert out[28 * 32768:].decode().split("\n")[0] == "16 by samplers" and QUIET in out[28 * 32768:].decode(), out[28 * 32768:]
worst = 0.0
for n in range(28):
    ideal = video(n)
    for side in 0, 1:
        off = np.abs(shots[n][:, 64 * side:][:, :64] - ideal).max()
        worst = max(worst, off)
        # lavapipe mixes 8 bits with weights of 8 bits, and the matrix makes twice as much of what is lost
        assert off <= (2 if n >= 12 else 1), (n, "shader" if side else "sampler", off, np.argwhere(np.abs(shots[n][:, 64 * side:][:, :64] - ideal).max(-1) > 1.01)[:4])

# --- Blocks of numbers for a frame: one for each of eight quads
out = run("blocks")
row = np.frombuffer(out[:32], np.uint8).reshape(8, 4)
assert np.abs(row - np.array([[0, round(255 * (1 - i / 8)), round(255 * i / 8), 255] for i in range(8)])).max() <= 1, row
assert out[32:].decode().split("\n")[0] == "eight and no more" and QUIET in out[32:].decode(), out[32:]

# --- Windows (AT-VK-19, AT-VK-20)
colour = lambda n: bytes(round(v * 4 * 255 / 1024) for v in (n * 20 % 256, n * 90 % 256, n * 50 % 256))
server = Server()
owner = Client(server)


def windows(name: int, keys: str) -> int:
    more = {"DISPLAY": server.display, "x": str(owner.visual)} if name else {}
    p = subprocess.Popen([f"{program.prefix}.O2", *arguments(driver, "window", name, **more)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    size, shown, sizes = (200, 100), 0, {"s": (100, 80), "l": (300, 200), "z": (0, 0)}

    def key(k: str) -> str:
        p.stdin.write(k)
        p.stdin.flush()
        return p.stdout.readline().strip() if k in "nc" else ""

    for k in keys:
        if k in sizes:
            size = sizes[k]
            if name and size[0]:
                owner.resize(name, *size)
            key(k)
        elif k == "c":
            assert re.fullmatch(r"taken [0-9]", key(k))
        elif not size[0]:
            assert key(k) == "no frame: Skipped"
        else:
            line = key(k)
            m = re.fullmatch(r"frame (\d+) (Presented|Suboptimal) (\d+) (\d+) \d 0", line)
            assert m and (int(m[3]), int(m[4])) == size, (line, size)
            shown += 1
            for tries in range(300 if name else 0):
                got = owner.pixels(name, *size)
                if got[:3] == colour(int(m[1])):
                    break
            assert not name or all(got[i:i + 3] == colour(int(m[1])) for i in range(0, len(got), 4)), (line, got[:3], colour(int(m[1])))
    key("q")
    rest = p.stdout.read().splitlines()
    assert p.wait() == 0 and rest[0] == "the surface is gone" and rest[1].startswith(QUIET), rest
    return shown


window = owner.window(200, 100)
keys = "nnnsnnlncnnznsnnslsnnclnq"[:-1]
shown = windows(window, keys) + windows(0, keys)
# A window that goes away before its time: no error, and nothing hangs
p = subprocess.Popen([f"{program.prefix}.O2", *arguments(driver, "window", window, DISPLAY=server.display, x=str(owner.visual))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
p.stdin.write("n")
p.stdin.flush()
assert p.stdout.readline().startswith("frame 1 Presented")
owner.destroy(window)
out, _ = p.communicate("nnnnnnq", timeout=60)
assert p.returncode == 0 and re.search(r"SurfaceLost|OutOfDate", out) and "the surface is gone" in out and "failed" not in out, out
server.close()

# --- Images for others (AT-VK-21)
lines = run("pool").decode().splitlines()
if lines == ["failed: EVkUnsupported", "nothing is wrong"]:
    pools = "not on this device"
elif not os.access("/dev/udmabuf", os.W_OK):
    pools = "not without /dev/udmabuf"
else:
    assert lines == ["Presented 0 0", "Presented 1 0", *["Presented 0 2", "Presented 1 2"][:2], "Presented 0 2", "Presented 1 0", "Presented 0 0", "Presented 1 2", "Presented 0 2", lines[-1]] and lines[-1].startswith(QUIET), lines
    pools = "9 frames"

# --- What a program does when its driver is lost (AT-VK-24)
SAID = [b"EDriverFault: the driver has crashed", b"EDriverDeadline: the driver gave no answer", b"EDriverProtocol: the driver answered nonsense", b"EVkDeviceLost: the device is lost", b"EDriverProtocol: the driver answered nonsense"]
[golden] = {re.search(rb"picture \d+", run("golden", 1, level=level))[0] for level in ("O0", "O2")}
jobs = [("lose", n) for n in range(5)] + [("nonsense", n) for n in range(14)]
with ThreadPoolExecutor(4) as pool:
    answers = list(pool.map(lambda j: run(*j, path=faulty, level="O0" if j[1] % 2 else "O2").splitlines(), jobs))
for (mode, n), lines in zip(jobs, answers):
    assert lines[0] == (SAID[n] if mode == "lose" else b"EDriverProtocol") and lines[1].decode().startswith(QUIET) and lines[2:] == [golden, b"0 files more"], (mode, n, lines)
assert run("golden", path=Path("/bin/true")) == b"no context: EDriverSpawn\n" and run("golden", VK_DRIVER_FILES="/nowhere.json") == b"no context: EVkUnsupported\n"

# --- What is compiled goes to a file (AT-VK-17). That of lavapipe has nothing in it but its head
with tempfile.TemporaryDirectory(dir=program.folder) as folder:
    for _ in range(2):
        assert golden in run("golden", 1, cache=folder)
    files = [p.name for p in Path(folder).rglob("*") if p.is_file()]
    assert all(re.fullmatch(r"65541-0-[0-9a-f]{32}\.bin", f) for f in files) and len(files) <= 1, files

# --- What it costs to have the driver in a process of its own (AT-VK-16)
poll, _, empty, _, frame = map(int, re.findall(r"\d+", run("expense", 11000, validation=False).decode()))
assert empty <= 1.5 * poll and frame <= 333_000, (poll, empty, frame)
print(f"WP-23 PASS: the scene is the same at -O0 and -O2, and within {np.abs(np.frombuffer(pictures[1], np.uint8).reshape(HEIGHT, WIDTH, 4) - want).max():.0f}/255 of its formula; {shown} frames in windows; images for others: {pools}; "
      f"28 pictures of video are within {worst:.0f}/255 of ITU's formulas; 5 losses and 14 lies are found out, and the next context draws the same picture. A call takes {empty / 1000:.0f} us, and a frame {frame / 1000:.0f} us more than its driver needs")
