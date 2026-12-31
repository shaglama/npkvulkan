#!/usr/bin/env python3
"""WP-33 (AT-VK-19 to 21, the driver's side): windows of an X server without a screen, surfaces of nobody, and images that others show. What is drawn is what stands in the window, also after its size has
changed many times; a window that goes away first costs no more than its surface; and the validation layer has nothing to say."""

import ctypes
import fcntl
import mmap
import os
from pathlib import Path
import random
import socket
import struct
import sys

from suite import ROOT
from vulkan import BULK, VULKAN_1_4, W, Driver, Refused, build, cmd, environment, failure, handle
from x11 import Client, Server

path = build("--sanitize", "--fault-inject")
REPLY, STAGING = W["CMD_AREA_BYTES"], W["STAGING_AT"]
BGRA, SRGB = W["FORMAT_B8G8R8A8_UNORM"], W["FORMAT_B8G8R8A8_SRGB"]
CLEARED = W["STAGE_CLEAR"], W["ACCESS_COPY_WRITE"], W["LAYOUT_COPY_TO"]
COPIED_TO = W["STAGE_COPY"], W["ACCESS_COPY_WRITE"], W["LAYOUT_COPY_TO"]
COPIED = W["STAGE_COPY"], W["ACCESS_COPY_READ"], W["LAYOUT_COPY_FROM"]
SHOWN = 0, 0, W["LAYOUT_PRESENT"]
floats = lambda *v: list(struct.unpack("<2q", struct.pack("<4f", *v)))


def turn(image: int, before: tuple[int, int, int], after: tuple[int, int, int]) -> list[int]:
    return cmd("BARRIERS", 1, 0, image, before[0], before[1], after[0], after[1], before[2], after[2], 0, 1)


class Show(Driver):
    def __init__(self, **env: str):
        super().__init__(path, environment(**env), VULKAN_1_4)
        assert self.started == 0, (failure(self.started), self.said())
        self.slot = 0

    def new(self) -> int:
        self.slot += 1
        return handle(self.slot)

    def flag(self, i: int) -> int:
        return self.caps[W["CAPS_FLAGS"] + i]

    def present(self, surface: int, index: int, *commands: list[int]) -> int:
        self.value += 1
        w = [w % 2**64 for c in commands for w in c]
        return self.call(3, surface, index, struct.pack(f"<{len(w)}Q", *w), self.value)

    def swapchain(self, surface: int, width: int, height: int, newest: int = 0) -> tuple[int, list[int], tuple[int, ...]]:
        """The result, the images and what they are like"""
        images = [self.new() for _ in range(8)]
        r = self.batch(cmd("MAKE_SWAPCHAIN", surface, width, height, newest, 8, REPLY, *images))
        count, *size = self.words(REPLY, 4)
        return r, images[:count], tuple(size)

    def acquire(self, surface: int, which: int = -1) -> tuple[int, int, int]:
        r = self.batch(cmd("ACQUIRE", surface, which, REPLY))
        return r, *self.words(REPLY, 2)

    def validation(self) -> list[int]:
        self.good(cmd("COUNTERS", REPLY))
        return self.words(REPLY, 2)


def picture(image: int, color: tuple[float, ...]) -> list[list[int]]:
    before = W["STAGE_ALL"], 0, 0           # what was there is of no use
    return [turn(image, before, CLEARED), cmd("CLEAR_IMAGE", image, *floats(*color)), turn(image, CLEARED, SHOWN)]


rng = random.Random(33)
colors = [tuple(rng.randrange(256) / 255 for _ in range(3)) + (1.0,) for _ in range(40)]
bgr = lambda c: bytes(round(v * 255) for v in (c[2], c[1], c[0]))

server = Server()
owner = Client(server)
window = owner.window(120, 90)
d = Show(DISPLAY=server.display, NPKVK_X11_VISUAL=str(owner.visual))
assert d.flag(8) == 1 and d.flag(12) == 1 and d.flag(13) == 1      # windows; without DRI3 its pictures are copied; and surfaces of nobody

frames = 0
for kind, name in (W["SURFACE_X11"], window), (W["SURFACE_HEADLESS"], 0):
    surface = d.new()
    d.good(cmd("CREATE_SURFACE", surface, kind, name, REPLY))
    see_through, copied = d.words(REPLY, 2)
    assert copied == (kind == W["SURFACE_X11"])
    old = []
    for turn_number, (width, height) in enumerate([(120, 90), (64, 200), (1, 1), (333, 17), (120, 90)]):
        if name:
            owner.resize(window, width, height)
        r, images, size = d.swapchain(surface, width, height, turn_number % 2)
        assert r >= 0 and size[:2] == (width, height) and size[2] in (0, SRGB) and 2 <= len(images) <= 8, (failure(r), images, size, d.said())
        for k in range(len(images) + 4):
            r, index, again = d.acquire(surface)
            assert r >= 0 and index < len(images), (failure(r), d.said())
            color = colors[frames % len(colors)]
            image = images[index]
            commands = picture(image, color)
            if k % 2:
                commands.append(cmd("DAMAGE", 2, 0, 0, 1, 1, 0, 0, width, height))
            r = d.present(surface, index, *commands)
            assert r >= 0 or failure(r)[1] == "SUBOPTIMAL", (failure(r), d.said())
            frames += 1
            if name:
                d.finish()
                # X shows it when it comes to it, which is not at once
                for _ in range(200):
                    got = owner.pixels(window, width, height)
                    if got[:3] == bgr(color):
                        break
                assert all(got[i:i + 3] == bgr(color) for i in range(0, len(got), 4)), (got[:8], bgr(color), k)
        for dead in old:
            try:
                d.batch(cmd("DESTROY", dead))
                raise AssertionError("an image of the last swapchain is still there")
            except Refused:
                pass
        old = images
    # An image that is taken is taken, and only that one can be shown
    r, index, _ = d.acquire(surface)
    for wrong, why in [(lambda: d.batch(cmd("ACQUIRE", surface, -1, REPLY)), "taken already"), (lambda: d.present(surface, index ^ 1), "not there to be drawn"), (lambda: d.present(images[0], index), "of kind"),
                       (lambda: d.batch(cmd("DESTROY", images[0])), "goes with its surface")]:
        value = d.value
        try:
            wrong()
            raise AssertionError(why)
        except Refused as refused:
            assert why in str(refused), refused
        d.value = value
    d.good(cmd("DESTROY", surface))         # with an image that was taken and never shown
    try:
        d.batch(cmd("DESTROY", images[0]))
        raise AssertionError("an image outlived its surface")
    except Refused:
        pass
assert d.validation() == [0, 0], d.said()

# --- A window that goes before its surface
surface = d.new()
d.good(cmd("CREATE_SURFACE", surface, W["SURFACE_X11"], window, REPLY))
r, images, _ = d.swapchain(surface, 120, 90)
r, index, _ = d.acquire(surface)
owner.destroy(window)
results = [d.present(surface, index, *picture(images[index], colors[0]))]
for _ in range(6):
    if results[-1] < 0 and failure(results[-1])[1] not in ("SUBOPTIMAL", "TIMEOUT"):
        break
    r, index, _ = d.acquire(surface)
    results.append(r if r < 0 else d.present(surface, index, *picture(images[index], colors[1])))
assert failure(results[-1])[1] in ("SURFACE_LOST", "OUT_OF_DATE"), [failure(r) for r in results]
r, *_ = d.swapchain(surface, 100, 100)
assert failure(r)[1] in ("SURFACE_LOST", "OUT_OF_DATE", "OTHER"), failure(r)
d.good(cmd("DESTROY", surface))
r = d.batch(cmd("CREATE_SURFACE", d.new(), W["SURFACE_X11"], 0x7FFFFF, REPLY))
assert r < 0, "a surface for a window that doesn't exist"
code, said = d.close()
assert code == 0 and "Sanitizer" not in said, said

# --- Without windows, and with a server that isn't there
for env, windows in ({}, 0), ({"DISPLAY": ":77", "NPKVK_X11_VISUAL": "33"}, 0), ({"DISPLAY": server.display}, 0):
    none = Show(**env)
    assert none.flag(8) == windows and none.flag(13) == 1
    try:
        none.batch(cmd("CREATE_SURFACE", none.new(), W["SURFACE_X11"], 5, REPLY))
        raise AssertionError("a window without a server")
    except Refused:
        pass
    assert none.close()[0] == 0
server.close()

# --- A pool of images that others show
LINEAR = 0
WIDTH, HEIGHT = 100, 60


def pool() -> str:
    d = Show()
    if not d.flag(9):
        return "this device has no images for others"
    p = d.new()
    r = d.batch(cmd("CREATE_POOL", p, 2, REPLY, 0x0123456789ABCDEF, LINEAR))
    if r < 0 and failure(r)[1] == "UNSUPPORTED":
        d.close()
        return "this device makes no such images"
    assert r >= 0 and d.words(REPLY, 1) == [1], (failure(r), d.words(REPLY, 1), d.said())
    images, files = [], []
    for i in range(3):
        image = d.new()
        r = d.batch(cmd("POOL_IMAGE", p, i, image, WIDTH, HEIGHT, SRGB, REPLY))
        if r < 0 and i == 0 and not os.access("/dev/udmabuf", os.W_OK):
            d.close()
            return "/dev/udmabuf can't be used by this user"
        assert r >= 0, (failure(r), d.said())
        modifier, size, planes, offset, *_ = d.words(REPLY, 11)
        pitch = d.words(REPLY, 11)[7]
        _, [file], _, _ = socket.recv_fds(d.control, 1, 4)
        assert (modifier, planes) == (LINEAR, 1) and pitch >= 4 * WIDTH and os.lseek(file, 0, os.SEEK_END) >= size >= offset + pitch * (HEIGHT - 1) + 4 * WIDTH
        images.append((image, offset, pitch))
        files.append(file)
    left = [0] * 3
    for frame in range(12):
        i = frame % 3
        image, offset, pitch = images[i]
        color = colors[frame]
        before = (W["STAGE_ALL"], 0, W["LAYOUT_GENERAL"] if left[i] else 0)
        after = W["STAGE_ALL"], 0, W["LAYOUT_GENERAL"]
        assert d.acquire(p, i)[1:] == (i, 0)
        r = d.present(p, i, turn(image, before, CLEARED), cmd("CLEAR_IMAGE", image, *floats(*color)), turn(image, CLEARED, after))
        assert r >= 0, (failure(r), d.said())
        left[i] = 1
        # DMA_BUF_IOCTL_SYNC waits for the fence that the frame has left
        with mmap.mmap(files[i], offset + pitch * HEIGHT, mmap.MAP_SHARED, mmap.PROT_READ) as m:
            fcntl.ioctl(files[i], 0x40086200, struct.pack("<Q", 1))
            rows = [m[offset + pitch * y:][:4 * WIDTH] for y in range(HEIGHT)]
            fcntl.ioctl(files[i], 0x40086200, struct.pack("<Q", 1 | 4))
        assert rows == [bytes([*bgr(color), 255]) * WIDTH] * HEIGHT, (rows[0][:8], color)
    d.finish()
    d.good(cmd("DESTROY", images[1][0]))
    again = d.new()
    d.good(cmd("POOL_IMAGE", p, 1, again, 7, 7, 0, REPLY))
    _, [file], _, _ = socket.recv_fds(d.control, 1, 4)
    os.close(file)
    d.good(cmd("DESTROY", p))
    assert d.validation() == [0, 0], d.said()
    for file in files:
        os.close(file)
    code, said = d.close()
    assert code == 0 and "Sanitizer" not in said, said
    return "12 frames in 3 images that this program has mapped"


pools = pool()
print(f"WP-33 PASS: {frames} frames in a window and on a surface of nobody, through 5 sizes, are what the X server has; a window that is gone costs only its surface; images for others: {pools}")
