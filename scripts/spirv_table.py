#!/usr/bin/env python3
"""scripts/spirv_table.py [GRAMMAR.json]

Writes src/spirv/spirv_table.npk from Khronos' own grammar of SPIR-V, spirv.core.grammar.json of SPIRV-Headers at the tag below, which it fetches into ~/.cache/npkvulkan when no file is given. With
--check it only says whether the table there is the same."""

import hashlib
import json
from pathlib import Path
import sys
import urllib.request

TAG = "vulkan-sdk-1.4.341.0"
URL = f"https://raw.githubusercontent.com/KhronosGroup/SPIRV-Headers/{TAG}/include/spirv/unified1/spirv.core.grammar.json"
SHA256 = "508e6677e27b0b58eac8395aa49a90ac1766a8d392c247a0aba7b03f4fdd85b9"
KEPT = Path.home() / ".cache/npkvulkan/fetch" / f"spirv.core.grammar-{TAG}.json"
OUT = Path(__file__).resolve().parents[1] / "src/spirv/spirv_table.npk"

# What the operands behind the result are, four bits for each
ID, LATER, WORD, STRING, IMAGE, MEMORY, IDS, LATERS, WORDS, SWITCH, MAYBE_ID, MAYBE_WORD, SPEC, PHI, NUMBERS = range(1, 16)
# Operands that may name something that is only defined later
FORWARD = {("OpBranch", 0), ("OpBranchConditional", 1), ("OpBranchConditional", 2), ("OpSwitch", 1), ("OpSelectionMerge", 0), ("OpLoopMerge", 0), ("OpLoopMerge", 1), ("OpFunctionCall", 0), ("OpEntryPoint", 1),
           ("OpEntryPoint", 3), ("OpExecutionMode", 0), ("OpExecutionModeId", 0), ("OpName", 0), ("OpMemberName", 0), ("OpDecorate", 0), ("OpMemberDecorate", 0), ("OpDecorateId", 0),
           ("OpDecorateString", 0), ("OpMemberDecorateString", 0), ("OpTypeForwardPointer", 0), ("OpGroupDecorate", 1), ("OpGroupMemberDecorate", 1), ("OpTypeStruct", 0)}
VENDORS = "INTEL", "NV", "NVX", "AMD", "AMDX", "ARM", "QCOM", "HUAWEI", "ALTERA", "VALVE", "NVIDIA"
OTHER_CLASSES = "@exclude", "Pipe", "Device-Side_Enqueue", "Graph", "Tensor", "Reserved"
KERNEL = {"Kernel", "Addresses", "Linkage", "Pipes", "DeviceEnqueue", "LiteralSampler", "NamedBarrier", "SubgroupDispatch", "PipeStorage", "Int8", "Float16Buffer"}


def shape(op: dict, kinds: dict) -> int:
    name, out, at, place = op["opname"], 0, 0, 0
    for operand in op.get("operands", []):
        kind, many = operand["kind"], operand.get("quantifier", "")
        if kind == "IdResultType":
            out |= 1 << 60
            continue
        if kind == "IdResult":
            out |= 1 << 61
            continue
        later = (name, place) in FORWARD
        place += 1
        category = kinds[kind]
        if kind == "ImageOperands":
            code = IMAGE
        elif kind == "MemoryAccess":
            code = MEMORY
        elif kind == "PairLiteralIntegerIdRef":
            code = SWITCH
        elif kind == "PairIdRefIdRef":
            code = PHI
        elif kind == "PairIdRefLiteralInteger":
            code = WORDS
        elif kind == "LiteralSpecConstantOpInteger":
            code = SPEC
        elif kind == "LiteralContextDependentNumber":
            code = NUMBERS
        elif kind == "LiteralString":
            code = STRING
        elif category == "Id":
            code = (LATERS if later else IDS) if many == "*" else MAYBE_ID if many == "?" else LATER if later else ID
        else:
            code = WORDS if many == "*" else MAYBE_WORD if many == "?" else WORD
        out |= code << 4 * at
        at += 1
    # Decorations and modes have what they need behind them
    if name in ("OpDecorate", "OpMemberDecorate", "OpExecutionMode", "OpLoopMerge"):
        out |= WORDS << 4 * at
    if name in ("OpDecorateId", "OpExecutionModeId"):
        out |= (LATERS if name == "OpExecutionModeId" else IDS) << 4 * at
    if name in ("OpDecorateString", "OpMemberDecorateString"):
        out |= STRING << 4 * at
    assert at < 15, name
    return out


def table(grammar: dict) -> str:
    kinds = {k["kind"]: k["category"] for k in grammar["operand_kinds"]}
    found = {}
    for op in grammar["instructions"]:
        name, needs = op["opname"], set(op.get("capabilities", []))
        if op["class"] in OTHER_CLASSES and name not in ("OpTerminateInvocation", "OpDemoteToHelperInvocation", "OpIsHelperInvocationEXT", "OpNoLine", "OpModuleProcessed", "OpDecorateId", "OpExecutionModeId"):
            continue
        if name.endswith(VENDORS) or any(c.endswith(VENDORS) for c in needs) or needs and needs <= KERNEL:
            continue
        found.setdefault(op["opcode"], (name, shape(op, kinds)))
    rows = sorted((code, *v) for code, v in found.items())
    lines = "".join(f"    {code}i64, {shape_}i64,{' ' * (28 - len(f'{code}{shape_}'))}// {name}\n" for code, name, shape_ in rows)
    return f"""mod:spirv_table;

// What each instruction of SPIR-V {grammar["major_version"]}.{grammar["minor_version"]} has behind its first word. scripts/spirv_table.py makes this file from the grammar in Khronos' SPIRV-Headers ({TAG}, MIT licence). Left out is what only
// OpenCL has, and what belongs to one vendor.

pub fixed int64:SHAPE_HAS_TYPE = {1 << 60}i64;
pub fixed int64:SHAPE_HAS_RESULT = {1 << 61}i64;

// The operands behind the type and the result, four bits for each, from the lowest ones on
pub fixed int64:OPERAND_NONE = 0i64;
pub fixed int64:OPERAND_ID = {ID}i64;
pub fixed int64:OPERAND_LATER = {LATER}i64;                 // may be defined behind this instruction
pub fixed int64:OPERAND_WORD = {WORD}i64;
pub fixed int64:OPERAND_STRING = {STRING}i64;
pub fixed int64:OPERAND_IMAGE = {IMAGE}i64;                 // a mask, and what its bits want
pub fixed int64:OPERAND_MEMORY = {MEMORY}i64;                // the same for accesses of memory
pub fixed int64:OPERAND_IDS = {IDS}i64;                   // any number of them
pub fixed int64:OPERAND_LATERS = {LATERS}i64;
pub fixed int64:OPERAND_WORDS = {WORDS}i64;
pub fixed int64:OPERAND_SWITCH = {SWITCH}i64;               // pairs of a number and a label
pub fixed int64:OPERAND_MAYBE_ID = {MAYBE_ID}i64;             // one or none
pub fixed int64:OPERAND_MAYBE_WORD = {MAYBE_WORD}i64;
pub fixed int64:OPERAND_SPEC = {SPEC}i64;                 // another instruction, without its first word, type and result
pub fixed int64:OPERAND_PHI = {PHI}i64;                  // pairs of a value and a label
pub fixed int64:OPERAND_NUMBERS = {NUMBERS}i64;              // a number of the type's size

fixed int64:SHAPE_COUNT = {len(rows)}i64;
// The number of each instruction and its shape
fixed int64[{2 * len(rows)}]:SHAPES = [
{lines.rstrip().rpartition(",")[0]}{lines.rstrip().rpartition(",")[2]}
];

// The shape of an instruction, or -1 for one that isn't in the table.
pub func:spirv_shape = int64(int64:opcode) never fails {{
    int64:a = 0i64;
    int64:z = SHAPE_COUNT;
    while (a < z) decreases (z - a) {{
        int64:m = (a + z) / 2i64;
        int64:code = SHAPES[2i64 * m];
        if (code == opcode) {{ pass SHAPES[(2i64 * m) + 1i64]; }}
        if (code < opcode) {{ a = m + 1i64; }} else {{ z = m; }}
    }}
    pass -1i64;
}};
"""


if __name__ == "__main__":
    names = [a for a in sys.argv[1:] if not a.startswith("--")]
    source = Path(names[0]) if names else KEPT
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(URL, timeout=60) as answer:
            source.write_bytes(answer.read())
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA256:
        sys.exit(f"{source} is not the grammar of {TAG}")
    text = table(json.loads(data))
    if "--check" in sys.argv:
        sys.exit(0 if OUT.read_text() == text else f"{OUT.name} isn't what the grammar gives")
    OUT.write_text(text)
    print(f"{OUT}: {text.count('i64,  ') and text.count('  // Op')} instructions")
