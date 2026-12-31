"""An X server without a screen (Xvfb), and as much of the X protocol as a test needs: a window, its size, and the pixels that are in it."""

import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import time


class Server:
    def __init__(self):
        assert shutil.which("Xvfb"), "no Xvfb (package xvfb)"
        self.folder = Path(tempfile.mkdtemp(prefix="npkvulkan-x-"))
        readable, writable = os.pipe()
        self.process = subprocess.Popen(["Xvfb", "-displayfd", str(writable), "-screen", "0", "640x480x24", "-nolisten", "tcp", "-noreset", "-ac"], pass_fds=(writable,), stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
        os.close(writable)
        # The number and the end of its line come one after the other, and a server that can't write the second one gives up
        with os.fdopen(readable) as line:
            self.display = f":{int(line.readline())}"

    def close(self) -> None:
        self.process.terminate()
        self.process.wait()
        shutil.rmtree(self.folder, ignore_errors=True)


class Client:
    """A connection to it, like that of the program whose window it is."""

    def __init__(self, server: Server):
        path = f"/tmp/.X11-unix/X{server.display[1:]}"
        for tries in range(20):             # a server that has just begun may turn the first one away
            self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                self.socket.connect(path)
                self.socket.sendall(struct.pack("<BxHHHH2x", ord("l"), 11, 0, 0, 0))
                good, _, _, words = struct.unpack("<BxHHH", self.read(8))
                break
            except (OSError, AssertionError):
                assert tries < 19, "no way into the X server"
                time.sleep(0.1)
        rest = self.read(4 * words)
        assert good == 1, rest
        self.base, _, _, vendor = struct.unpack_from("<IIIH", rest, 4)
        formats = rest[21]
        screen = 32 + (vendor + 3 & -4) + 8 * formats
        self.root, _, _, _, _, self.width, self.height = struct.unpack_from("<IIIIIHH", rest, screen)
        self.visual, _, _, self.depth, depths = struct.unpack_from("<IBBBB", rest, screen + 32)
        self.visuals, at = {}, screen + 40
        for _ in range(depths):
            depth, count = struct.unpack_from("<BxH", rest, at)
            at += 8
            for _ in range(count):
                self.visuals.setdefault(depth, []).append(struct.unpack_from("<I", rest, at)[0])
                at += 24
        self.sequence, self.next_id = 0, 0

    def read(self, size: int) -> bytes:
        got = b""
        while len(got) < size:
            more = self.socket.recv(size - len(got))
            assert more, "the X server has gone"
            got += more
        return got

    def request(self, opcode: int, data: int, body: bytes) -> None:
        body += bytes(-len(body) % 4)
        self.socket.sendall(struct.pack("<BBH", opcode, data, 1 + len(body) // 4) + body)
        self.sequence += 1

    def answer(self) -> bytes:
        """The answer to the last request; events and errors before it are of no interest, unless the error is its own"""
        while True:
            head = self.read(32)
            sequence = struct.unpack_from("<H", head, 2)[0]
            if head[0] == 1:
                rest = self.read(4 * struct.unpack_from("<I", head, 4)[0])
                if sequence == self.sequence & 0xFFFF:
                    return head + rest
            elif head[0] == 0 and sequence == self.sequence & 0xFFFF:
                raise RuntimeError(f"error {head[1]} of the X server")

    def window(self, width: int, height: int) -> int:
        self.next_id += 1
        window = self.base + self.next_id
        self.request(1, self.depth, struct.pack("<IIhhHHHHII", window, self.root, 0, 0, width, height, 0, 1, self.visual, 0))
        self.request(8, 0, struct.pack("<I", window))           # it is there to be seen
        self.wait()
        return window

    def resize(self, window: int, width: int, height: int) -> None:
        self.request(12, 0, struct.pack("<IH2xII", window, 4 | 8, width, height))
        self.wait()

    def destroy(self, window: int) -> None:
        self.request(4, 0, struct.pack("<I", window))
        self.wait()

    def wait(self) -> None:
        self.request(43, 0, b"")            # GetInputFocus, which has an answer when all before it is done
        self.answer()

    def pixels(self, window: int, width: int, height: int) -> bytes:
        """What is in it, as BGRX"""
        self.request(73, 2, struct.pack("<IhhHHI", window, 0, 0, width, height, 0xFFFFFFFF))
        return self.answer()[32:32 + 4 * width * height]
