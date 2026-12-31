#!/usr/bin/env python3
"""scripts/wire_header.py [--check]

Writes driver/npkvk_wire_abi.h, the C side of src/contracts/wire_opcodes.npk: the same names with NPKVK_ before them, the same numbers and the same comments."""

from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "driver/npkvk_wire_abi.h"
HEAD = """/* The wire between npkvulkan and its driver. scripts/wire_header.py makes this file from
 * src/contracts/wire_opcodes.npk: change that one. */
#ifndef NPKVK_WIRE_ABI_H
#define NPKVK_WIRE_ABI_H

"""


def header() -> str:
    out = [HEAD]
    text = (ROOT / "src/contracts/wire_opcodes.npk").read_text()
    for line in text.partition("\n\n")[2].splitlines():
        if m := re.fullmatch(r"pub fixed int64:(\w+) = (-?\d+)i64;(?:\s*// (.*))?", line):
            number = f"{int(m[2]):#06x}" if m[1].startswith("OP_") else m[2]
            out.append(f"#define NPKVK_{m[1]:<20} {number}{'' if abs(int(m[2])) < 1 << 31 else 'LL'}" + (f"  /* {m[3]} */" if m[3] else "") + "\n")
        elif m := re.fullmatch(r"\s*// (.*)", line):
            out.append(f"/* {m[1].removeprefix('--- ')} */\n")
        elif not line.strip():
            out.append("\n")
        else:
            sys.exit(f"wire_opcodes.npk has a line that is no number: {line}")
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).rstrip() + "\n\n#endif\n"


if __name__ == "__main__":
    text = header()
    if "--check" in sys.argv:
        sys.exit(0 if OUT.exists() and OUT.read_text() == text else f"{OUT.name} isn't what wire_opcodes.npk gives")
    OUT.write_text(text)
    print(f"{OUT}: {text.count('#define') - 1} numbers")
