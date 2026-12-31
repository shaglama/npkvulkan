#!/usr/bin/env python3
"""npkc for scripts/build.sh (NPKC=tests/npkc_prepared.py), with its IR rewritten for NIKOS.

scripts/nikos_gate.py restates npkc's guards before the analysis. A relation that
does not hold would hide faults, but it also traps when the program runs. So a test
that runs programs built this way checks the relations with everything it does.
"""
from pathlib import Path
import os
import re
import subprocess
import sys

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_nikos.sh"


def main() -> None:
    subprocess.run([os.environ.get("REAL_NPKC") or "npkc", *sys.argv[1:]], check=True)
    ir = Path(sys.argv[sys.argv.index("-o") + 1])
    subprocess.run([SCRIPT, "--rewrite", ir, ir], check=True)
    # npkc puts the target first, and build.sh reads it there.
    text = ir.read_text()
    target = re.findall(r"^target .*\n", text, re.M)
    ir.write_text("".join(target) + re.sub(r"^target .*\n", "", text, flags=re.M))


if __name__ == "__main__":
    main()
