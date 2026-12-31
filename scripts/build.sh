#!/usr/bin/env bash
# scripts/build.sh [-o DIR] [--ir-only] [program.npk]
# Prints the output prefix. A normal build produces PREFIX.ll, PREFIX.obligations/,
# PREFIX.O2.ll, PREFIX.O0 and PREFIX.O2. The caller owns DIR (a fresh temporary
# directory by default); inside the checkout it can only be build/. Uses Python 3.11+ tomllib to read pinned flag arrays
# from nitpick.toml without shell evaluation.
set -euo pipefail
export PATH="${LLVM_BIN:-/usr/lib/llvm-20/bin}:$PATH:$HOME/.local/bin"
exec python3 -I - "$0" "$@" <<'PY'
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

script = Path(sys.argv[1]).resolve()
root = script.parents[1]
with (root / "nitpick.toml").open("rb") as f:
    manifest = tomllib.load(f)
toolchain = manifest["toolchain"]

parser = argparse.ArgumentParser(prog=script.name, description="Build static Nitpick programs at -O0 and -O2.")
parser.add_argument("source", nargs="?", type=Path, default=root / manifest["build"]["entry"])
parser.add_argument("-o", "--out-dir", type=Path, help="output directory: outside the checkout, or build/ in it, which git ignores")
parser.add_argument("--ir-only", action="store_true", help="emit only LLVM IR and proof obligations")
args = parser.parse_args(sys.argv[2:])


def fail(message):
    sys.exit(f"[build] FAIL: {message}")


def run(*command):
    subprocess.run(command, stdout=sys.stderr, check=True)


def build():
    source = args.source.resolve()
    if not source.is_file() or source.suffix != ".npk":
        fail(f"expected a Nitpick source file, got {source}")
    compiler = os.environ.get("NPKC") or "npkc"
    npkc = shutil.which(compiler)
    if not npkc:
        fail(f"{compiler} not found or not executable (set NPKC)")
    if not args.ir_only:
        runtime = Path(os.environ.get("NPKRT") or Path.home() / ".local/lib/nitpick/npkrt.o")
        if not os.environ.get("NPKRT") and not runtime.is_file():
            runtime = Path(npkc).with_name("npkrt.o")
        if not runtime.is_file():
            fail(f"{runtime} not found (set NPKRT)")
        for tool in ("opt", "llc", "ld.lld"):
            version = subprocess.check_output([tool, "--version"], text=True).splitlines()[0]
            if toolchain["llvm"] not in version.split():
                fail(f"{tool} needs LLVM {toolchain['llvm']}, found {version} (set LLVM_BIN)")

    directory = (args.out_dir or Path(tempfile.mkdtemp(prefix=manifest["project"]["name"] + "-"))).resolve()
    if directory.is_relative_to(root) and not directory.is_relative_to(root / "build"):
        fail(f"choose an output directory outside {root}")
    directory.mkdir(parents=True, exist_ok=True)
    prefix = str(directory / source.stem)
    ir = prefix + ".ll"
    obligations = prefix + ".obligations"
    Path(obligations).mkdir(exist_ok=True)
    run(npkc, "--extra-picky=no-wildx", "--obligations", obligations, source, "-o", ir)
    with open(ir) as f:
        for key in ("datalayout", "triple"):
            if f.readline().strip() != f'target {key} = "{toolchain[key]}"':
                fail(f"IR target {key} differs from nitpick.toml")

    if not args.ir_only:
        run("opt", *toolchain["opt-flags"], ir, "-o", prefix + ".O2.ll")
        for suffix, flags, text in ((".O0", "llc-flags", ir),
                                    (".O2", "llc-opt-flags", prefix + ".O2.ll")):
            exe = prefix + suffix
            run("llc", *toolchain[flags], text, "-o", exe + ".o")
            run("ld.lld", *toolchain["lld-flags"], "-o", exe, exe + ".o", runtime)
    print(prefix)


try:
    build()
except (OSError, subprocess.CalledProcessError) as error:
    fail(error)
PY
