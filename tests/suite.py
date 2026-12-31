"""What the drivers tests/wpNN_*.py share: building and running a test program, the proof gate, and numpy for the references, which
are written in Python with floating point. `python3 tests/suite.py --references` puts it in ~/.cache/npkvulkan, and with it Khronos' validation layer where that isn't installed."""

from concurrent.futures import ThreadPoolExecutor
import atexit
import hashlib
import multiprocessing
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
CACHE = Path.home() / ".cache/npkvulkan"
LEVELS = "O0", "O2"
SIBLINGS = "nitpick",


def enum(name: str, source: str) -> list[str]:
    """The variants of an enum of the library, in the order of their numbers."""
    body = re.search(rf"enum:{name} = {{(.*?)}};", (ROOT / "src" / source).read_text(), re.S)[1]
    return re.findall(r"(\w+);", re.sub("//.*", "", body))


for modules in CACHE.glob(f"venv/lib/python3.{sys.version_info.minor}/site-packages"):
    sys.path.insert(0, str(modules))


def sources_hash() -> str:
    """Of everything that a program of the tests is built from."""
    total = hashlib.sha256()
    for folder in ROOT / "src", ROOT / "tests", ROOT / "scripts", *(ROOT.parent / s / "lib" for s in SIBLINGS):
        for path in sorted(p for p in folder.rglob("*") if p.suffix in (".npk", ".sh")):
            total.update(f"{path}\n".encode() + path.read_bytes())
    total.update((ROOT / "nitpick.toml").read_bytes() + str(shutil.which("npkc")).encode())
    return total.hexdigest()[:20]


def spread(work, items: list, jobs: int = 6) -> list:
    """[work(i) for i in items], in several processes that begin as copies of this one"""
    global job
    job = work
    with multiprocessing.get_context("fork").Pool(jobs) as pool:
        return pool.map(run_job, items, chunksize=max(1, len(items) // (jobs * 8)))


def run_job(item):
    return job(item)


class Program:
    """A Nitpick program, built at -O0 and -O2. The build is kept in ~/.cache/npkvulkan/build until a source changes, so
    that several drivers can share it."""

    def __init__(self, source: Path):
        self.folder = Path(tempfile.mkdtemp(prefix=f"npkvulkan-{source.stem}-"))
        atexit.register(shutil.rmtree, self.folder, ignore_errors=True)
        builds = CACHE / "build"
        kept = builds / f"{sources_hash()}-{source.stem}"
        if not kept.is_dir():
            builds.mkdir(parents=True, exist_ok=True)
            if subprocess.run([SCRIPTS / "build.sh", "-o", self.folder / "program", source], stdout=subprocess.DEVNULL).returncode:
                sys.exit(f"{source.name} does not build")
            for old in builds.iterdir():
                if time.time() - old.stat().st_mtime > 3600 and not old.name.startswith(sources_hash()):
                    shutil.rmtree(old, ignore_errors=True)
            half = Path(tempfile.mkdtemp(dir=builds))
            shutil.copytree(self.folder / "program", half, dirs_exist_ok=True)
            try:
                half.rename(kept)
            except OSError:         # another driver was faster
                shutil.rmtree(half)
        self.prefix = kept / source.stem
        self.ir = Path(f"{self.prefix}.ll")

    def run(self, *args, level: str = "O2", status: int | None = 0, timeout: float = 600) -> bytes:
        """What the program prints. An exit code other than `status` fails; None takes any below 90, failsafe's first."""
        result = subprocess.run([f"{self.prefix}.{level}", *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        good = 0 <= result.returncode < 90 if status is None else result.returncode == status
        said = result.stderr.decode(errors="replace")[-500:]
        assert good, f"{self.prefix.name}.{level} {' '.join(map(str, args))}: exit code {result.returncode} {said}"
        return result.stdout

    def both(self, *args, status: int | None = 0) -> bytes:
        """The same at -O0 and -O2, which have to print the same."""
        with ThreadPoolExecutor(2) as jobs:
            plain, fast = jobs.map(lambda level: self.run(*args, level=level, status=status), LEVELS)
        assert plain == fast, f"{self.prefix.name} {args}: -O0 and -O2 differ"
        return fast

    def batch(self, what: str | list[str], cases: list[tuple], both: bool = False, many: bool = False) -> list[tuple]:
        """Runs many cases in one process (tests/batch.npk). A case is up to six integers and then bytes, an answer is
        four integers and then bytes. With `many` a case may have any number of answers."""
        with tempfile.NamedTemporaryFile(dir=self.folder) as file:
            for *numbers, data in cases:
                file.write(struct.pack("<7q", len(data), *numbers, *[0] * (6 - len(numbers))) + data)
            file.flush()
            command = [*([what] if isinstance(what, str) else what), file.name]
            out = self.both(*command) if both else self.run(*command)
        answers, at = [], 0
        while at < len(out):
            size, *numbers = struct.unpack_from("<5q", out, at)
            answers.append((*numbers, out[at + 40:at + 40 + size]))
            at += 40 + size
        assert at == len(out) and (many or len(answers) == len(cases)), f"{what}: {len(answers)} answers to {len(cases)} cases"
        return answers

    def no_floats(self) -> None:
        """No instruction of the program works with floating point."""
        body = [line for line in self.ir.read_text().splitlines() if line.startswith("  ")]
        found = [line for line in body if re.search(r"\b(half|bfloat|float|double|fp128|x86_fp80)\b", line)]
        assert body and not found, found[:3]

    def prove(self, *entries: str, traps: str | None = None, domains: str = "", models: tuple[str, ...] = ()) -> None:
        """Every check that NIKOS makes on what these functions reach is proven. Without names: nikos_proof_harness.
        `domains="interval"` leaves out the manifest's domain, which takes long on large functions. `models` are those of
        scripts/verify_nikos.sh, without the `npk.` of both names."""
        extra = (["--traps", traps] if traps is not None else []) + (["--domains", domains] if domains else [])
        for model in models:
            extra += ["--model", "npk." + model.replace("=", "=npk.")]
        def one(entry: str) -> str:
            command = [SCRIPTS / "verify_nikos.sh", *extra, self.ir]
            if entry:
                command.append(f"npk.{self.prefix.name}.{entry}")
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            assert result.returncode == 0, result.stdout
            return result.stdout.strip()
        with ThreadPoolExecutor(4) as jobs:
            for line in jobs.map(one, entries or ("",)):
                print(line)


def get_references() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, "-m", "venv", CACHE / "venv"], check=True)
    subprocess.run([CACHE / "venv/bin/pip", "install", "--quiet", "--no-deps", "--only-binary=:all:", "--require-hashes",
                    "-r", ROOT / ".github/ci/requirements.txt"], check=True)
    print(f"numpy is in {CACHE}")
    if not Path("/usr/share/vulkan/explicit_layer.d/VkLayer_khronos_validation.json").exists():
        get_layer()


def get_layer() -> None:
    """The validation layer of this system's packages, without installing it: Debian and Ubuntu let everybody download a package."""
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(["apt-get", "download", "vulkan-validationlayers"], cwd=folder, check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["dpkg", "-x", *Path(folder).glob("*.deb"), folder], check=True)
        layer = CACHE / "layer"
        layer.mkdir(exist_ok=True)
        [library] = Path(folder).rglob("libVkLayer_khronos_validation.so")
        shutil.copy(library, layer)
        [manifest] = Path(folder).rglob("VkLayer_khronos_validation.json")
        (layer / manifest.name).write_text(manifest.read_text().replace(f'"{library.name}"', f'"{layer / library.name}"'))
    print(f"the validation layer is in {layer}")


if __name__ == "__main__":
    if sys.argv[1:] != ["--references"]:
        sys.exit("usage: python3 tests/suite.py --references")
    get_references()
