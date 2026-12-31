"""The driver without Nitpick: starts it as Nitpick's bridge does (nitpick/sdk/npkdrv.h) and speaks with it. So a test can look at the driver alone, built with sanitizers, and say
anything to it. Also what of Vulkan there is on this machine: Mesa's lavapipe, which draws on the CPU, and Khronos' validation layer, which finds wrong uses of Vulkan."""

import ctypes
import fcntl
import mmap
import os
from pathlib import Path
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile

from suite import CACHE, ROOT, SCRIPTS

W = {m[1]: int(m[2]) for m in re.finditer(r"pub fixed int64:(\w+) = (-?\d+)i64;", "".join((ROOT / "src/contracts" / f).read_text() for f in ("wire_opcodes.npk", "types_limits.npk")))}
RING = 4
BULK = 256 + 32 * RING
VULKAN_1_3, VULKAN_1_4 = W["VULKAN_1_3"], W["VULKAN_1_4"]
INTERFACE = ["vkdrv_handshake_caps=int64(int64,uint8[],int64)", "vkdrv_submit_batch=int64(uint8[],int64)", "vkdrv_poll_timeline=int64(int64)",
             "vkdrv_present_frame=int64(int64,int64,uint8[],int64)"]
CODES = {W[n]: n[2:] for n in W if n.startswith("R_")}


def lavapipe() -> str:
    """The manifest of Mesa's CPU device, which has another name on every system."""
    for folder in "/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d", "/usr/local/share/vulkan/icd.d":
        for path in sorted(Path(folder).glob("lvp_icd*.json")):
            return str(path)
    sys.exit("no lavapipe (package mesa-vulkan-drivers)")


def layer_folder() -> Path:
    for folder in CACHE / "layer", Path("/usr/share/vulkan/explicit_layer.d"):
        if (folder / "VkLayer_khronos_validation.json").exists():
            return folder
    sys.exit("no VK_LAYER_KHRONOS_validation (package vulkan-validationlayers, or python3 tests/suite.py --references)")


def environment(validation: bool = True, **more: str) -> dict[str, str]:
    """What the tests start every driver with: this device and no other, and as few threads as a build server has."""
    env = {"VK_DRIVER_FILES": lavapipe(), "LP_NUM_THREADS": "2", "VK_LOADER_LAYERS_DISABLE": "~implicit~"}
    if validation:
        env |= {"VK_INSTANCE_LAYERS": "VK_LAYER_KHRONOS_validation", "VK_LAYER_PATH": str(layer_folder())}
    return env | more


def build(*flags: str) -> Path:
    done = subprocess.run([SCRIPTS / "build_driver.sh", *flags], stdout=subprocess.PIPE, text=True)
    assert done.returncode == 0, "the driver does not build"
    return Path(done.stdout.split()[-1])


def hash_of(interface: list[str]) -> int:
    h = 0xCBF5DAE484222325
    for one in interface:
        for byte in one.encode() + b";":
            h = (h ^ byte) * 0x100000001B3 % 2**64
    return h


class Refused(Exception):
    pass


class Died(Exception):
    pass


def handle(slot: int, gen: int = 1) -> int:
    return gen << 32 | slot


def cmd(op: str, *fields: int) -> list[int]:
    return [W["OP_" + op] | 2 * (1 + len(fields)) << 32, *fields]


class Driver:
    def __init__(self, path: Path, env: dict[str, str] | None = None, api: int = VULKAN_1_4, interface: list[str] = INTERFACE, start: bool = True):
        self.size = BULK + W["SHM_BYTES"]
        # By their numbers: a Python that was built for old systems doesn't have the names
        memory = ctypes.CDLL(None, use_errno=True).syscall(319, b"npkdrv", 3)       # memfd_create, MFD_CLOEXEC | MFD_ALLOW_SEALING
        assert memory >= 0, ctypes.get_errno()
        os.ftruncate(memory, self.size)
        fcntl.fcntl(memory, 1033, 7)            # F_ADD_SEALS: neither smaller, nor larger, nor other seals
        self.shared = mmap.mmap(memory, self.size)
        struct.pack_into("<QIIQQ", self.shared, 0, 0x4E504B4452563033, 3, RING, BULK, self.size - BULK)
        self.control, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.stderr = tempfile.TemporaryFile()
        self.process = subprocess.Popen([path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=self.stderr, close_fds=False, preexec_fn=lambda: os.dup2(theirs.fileno(), 3),
                                        env={"UBSAN_OPTIONS": "print_stacktrace=1", "ASAN_OPTIONS": "detect_leaks=0"})
        theirs.close()
        self.sequence = self.head = 0
        socket.send_fds(self.control, [struct.pack("<HHIIQQ", 1, 0, 20, 3, self.size, hash_of(interface))], [memory])
        os.close(memory)
        self.value = 0
        if self.receive(12, 10) != struct.pack("<HHII", 0x8001, 0, 4, 3):
            raise Died("no INIT_ACK: " + self.said())
        if start:
            block = b"".join(f"{k}={v}\0".encode() for k, v in (environment() if env is None else env).items())
            self.started = self.call(0, api, block, W["CMD_AREA_BYTES"])
            self.caps = self.words(W["CMD_AREA_BYTES"], W["CAPS_WORDS"])

    def said(self) -> str:
        self.stderr.seek(0)
        return self.stderr.read().decode(errors="replace")[-6000:]

    def receive(self, size: int, seconds: float) -> bytes:
        got = b""
        while len(got) < size:
            if not select.select([self.control], [], [], seconds)[0]:
                self.process.kill()
                raise Died(f"no answer in {seconds} seconds: {self.said()}")
            more = self.control.recv(size - len(got))
            if not more:
                raise Died(f"exit code {self.process.wait()}: {self.said()}")
            got += more
        return got

    def call(self, number: int, *arguments, seconds: float = 60) -> int:
        """Slots of 8 bytes, two for bytes, which come behind all of them, as the stub that Nitpick's compiler makes does it."""
        slots, tail = [], b""
        begins = 8 * sum(2 if isinstance(a, bytes) else 1 for a in arguments)
        for a in arguments:
            if isinstance(a, bytes):
                slots += [begins + len(tail), len(a)]
                tail += a + bytes(-len(a) % 8)
            else:
                slots.append(a)
        body = struct.pack(f"<{len(slots)}Q", *(s % 2**64 for s in slots)) + tail
        answer = BULK + (len(body) + 7 & -8)
        assert answer + 8 <= BULK + W["CMD_AREA_BYTES"], "too much for one call"
        self.shared[BULK:BULK + len(body)] = body
        struct.pack_into("<IIQQQ", self.shared, 256 + 32 * (self.head % RING), self.sequence % 2**32, number, BULK, len(body), answer)
        self.head += 1
        struct.pack_into("<q", self.shared, 64, self.head)
        try:
            self.control.sendall(struct.pack("<HHIII", 2, 0, 8, self.sequence % 2**32, number))
            packet = self.receive(16, seconds)
        except (BrokenPipeError, ConnectionResetError):
            raise Died(f"exit code {self.process.wait()}: {self.said()}") from None
        assert packet[:12] == struct.pack("<HHII", 0x8002, 0, 8, self.sequence % 2**32), packet
        self.sequence += 1
        if struct.unpack("<I", packet[12:])[0]:
            raise Refused(self.said().splitlines()[-1])
        return struct.unpack_from("<q", self.shared, answer)[0]

    def words(self, at: int, count: int) -> list[int]:
        return list(struct.unpack_from(f"<{count}q", self.shared, BULK + at))

    def batch(self, *commands: list[int], frame: bool = False, seconds: float = 60) -> int:
        """Commands in one call. With `frame` the GPU gets them, and the next value of the timeline says when they are over."""
        self.value += frame
        words = [w % 2**64 for c in commands for w in c]
        try:
            result = self.call(1, struct.pack(f"<{len(words)}Q", *words), self.value if frame else 0, seconds=seconds)
        except Refused:
            self.value -= frame
            raise
        return result

    def good(self, *commands: list[int], frame: bool = False) -> None:
        r = self.batch(*commands, frame=frame)
        assert r >= 0, (failure(r), self.said())

    def finish(self) -> None:
        for _ in range(300):        # a call waits for the GPU no longer than a tenth of a second
            r = self.call(2, self.value)
            if r >= self.value:
                return
            assert failure(r) == (0, "TIMEOUT"), (failure(r), self.said())
        raise AssertionError("the GPU is never done")

    def close(self) -> tuple[int, str]:
        """Its exit code and all that it has said."""
        self.control.sendall(struct.pack("<HHI", 0xFF, 0, 0))
        self.control.shutdown(socket.SHUT_WR)
        try:
            code = self.process.wait(30)
        except subprocess.TimeoutExpired:
            self.process.send_signal(signal.SIGABRT)
            code = self.process.wait()
        said = self.said()
        self.stderr.close()
        self.control.close()
        self.shared.close()
        return code, said


def failure(result: int) -> tuple[int, str] | None:
    """The command that a call stopped at, and why; None for one that did all."""
    return None if result >= 0 else ((-result >> 8) - 1, CODES[-result & 255])
