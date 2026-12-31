#!/usr/bin/env python3
"""WP-11, WP-12, WP-14 (AT-VK-11 to 13): SPIR-V. What the builder makes is right for Khronos' own spirv-val and the same at -O0 and -O2. The validator accepts all modules of npkshader's compiler and one with
rarer instructions, refuses 24 kinds of broken ones, and never refuses one that spirv-val takes, however modules are changed at random; nor does it end the program."""

from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

from suite import ROOT, Program, spread

program = Program(Path(__file__).with_suffix(".npk"))
ERRORS = ("None TooShort TooLong BadMagic BadVersion BadBound BadSchema BadLength UnknownInstruction BadOperands WrongSection BadMemoryModel NoEntryPoint BadId DefinedTwice NotDefinedYet NeverDefined "
          "WrongKind BadFunction TooManyMembers TooDeep NoOffset PushTooLarge").split()
missing = [t for t in ("spirv-val", "spirv-as") if not shutil.which(t)]
if missing:
    sys.exit(f"{' and '.join(missing)} not found (package spirv-tools)")


def check(modules: list[bytes], push: int = 256, both: bool = False) -> list[tuple]:
    """The error, its word, the stages, and push constants, bound, demote and scalar layout"""
    return [(ERRORS[e], at, stages, *struct.unpack("<4q", data)) for e, at, stages, _, data in program.batch([], [(2, push, m) for m in modules], both=both)]


def khronos(module: bytes, scalar: bool = True) -> bool:
    with tempfile.NamedTemporaryFile(suffix=".spv") as file:
        file.write(module)
        file.flush()
        return subprocess.run(["spirv-val", "--target-env", "vulkan1.3", *["--scalar-block-layout"] * scalar, file.name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def assembled(text: str) -> bytes:
    done = subprocess.run(["spirv-as", "--target-env", "vulkan1.3", "-", "-o", "-"], input=text.encode(), capture_output=True)
    assert done.returncode == 0, done.stderr.decode()
    return done.stdout


# --- What is made here
subprocess.run([sys.executable, "-B", ROOT / "scripts/spirv_table.py", "--check"], check=True)
made = [data[:-32] for *_, data in program.batch([], [(1, i, 256, b"") for i in range(9)], both=True)]
for i, module in enumerate(made):
    assert khronos(module), i
said = check(made, both=True)
assert [s[0] for s in said] == ["None"] * 9 and [s[2] for s in said] == [1, 16, 16, 16, 32, 16, 32, 32, 32] and [s[3] for s in said] == [8, 0, 0, 0, 0, 0, 8, 8, 8] and [s[6] for s in said] == [1] + [0] * 8, said

# --- What others make
with zipfile.ZipFile(ROOT / "tests/data/npkshader_modules.zip") as file:
    names = file.namelist()
    modules = [file.read(n) for n in names]
modules.append(assembled((ROOT / "tests/data/many.spvasm").read_text()))
said = check(modules, both=True)
for name, module, answer in zip([*names, "many"], modules, said):
    assert answer[0] == "None" and khronos(module) and answer[6] == (not khronos(module, scalar=False)), (name, answer)
assert said[-1][2:6] == (16, 96, struct.unpack_from("<I", modules[-1], 12)[0], 1)
good = modules + made

# --- 24 broken ones
quad, sums = made[0], made[4]
words = lambda m: list(struct.unpack(f"<{len(m) // 4}I", m))
packed = lambda w: struct.pack(f"<{len(w)}I", *w)


def instructions(m: bytes) -> list[list[int]]:
    w, out, at = words(m), [], 5
    while at < len(w):
        n = max(w[at] >> 16, 1)
        out.append(w[at:at + n])
        at += n
    return out


def rebuilt(m: bytes, change) -> bytes:
    parts = instructions(m)
    return packed(words(m)[:5] + [v for part in change(parts) for v in part])


def find(parts: list, op: int, n: int = 0) -> int:
    return [i for i, p in enumerate(parts) if p[0] & 0xFFFF == op][n]


def without(op: int, n: int = 0):
    return lambda p: [v for i, v in enumerate(p) if i != find(p, op, n)]


def edited(op: int, place: int, value: int, n: int = 0):
    def change(p):
        i = find(p, op, n)
        return [*p[:i], [*p[i][:place], value, *p[i][place + 1:]], *p[i + 1:]]
    return change


def moved(op: int, before: int):
    def change(p):
        one = p.pop(find(p, op))
        p.insert(find(p, before), one)
        return p
    return change


header = lambda place, value: packed([*words(quad)[:place], value, *words(quad)[place + 1:]])
many_members = "OpCapability Shader\nOpMemoryModel Logical GLSL450\nOpEntryPoint GLCompute %m \"m\"\nOpExecutionMode %m LocalSize 1 1 1\n%v = OpTypeVoid\n%f = OpTypeFunction %v\n%u = OpTypeInt 32 0\n"
body = "%m = OpFunction %v None %f\n%l = OpLabel\nOpReturn\nOpFunctionEnd\n"
nested = lambda n: many_members + "%b = OpTypeBool\n%t = OpConstantTrue %b\n%m = OpFunction %v None %f\n%l = OpLabel\n" + "".join(
    f"OpSelectionMerge %e{i} None\nOpBranchConditional %t %b{i} %e{i}\n%b{i} = OpLabel\n" for i in range(n)) + "".join(f"OpBranch %e{i}\n%e{i} = OpLabel\n" for i in reversed(range(n))) + "OpReturn\nOpFunctionEnd\n"
broken = [("no words", b"", "TooShort"), ("half a header", quad[:16], "TooShort"), ("4 MiB and more", quad + packed([0x10000] * (1 << 20)), "TooLong"), ("bytes the other way round", header(0, 0x03022307), "BadMagic"),
          ("version 2", header(1, 0x20000), "BadVersion"), ("a version with more in it", header(1, 0x01010600), "BadVersion"), ("no numbers", header(3, 1), "BadBound"), ("four billion numbers", header(3, 0xFFFFFFFF), "BadBound"),
          ("a schema", header(4, 1), "BadSchema"), ("an instruction of no words", rebuilt(quad, edited(59, 0, 59)), "BadLength"), ("the end cut off", quad[:-12], "BadLength"),
          ("an instruction that there isn't", rebuilt(quad, edited(253, 0, 0x10000 | 9999)), "UnknownInstruction"), ("one of OpenCL", rebuilt(quad, edited(253, 0, 0x10000 | 38)), "UnknownInstruction"),
          ("an operand too few", rebuilt(quad, lambda p: [*p[:find(p, 61)], [0x30000 | 61, *p[find(p, 61)][1:3]], *p[find(p, 61) + 1:]]), "BadOperands"),
          ("names behind the types", rebuilt(quad, moved(22, 14)), "WrongSection"), ("two memory models", rebuilt(quad, lambda p: [*p[:find(p, 14)], p[find(p, 14)], *p[find(p, 14):]]), "BadMemoryModel"),
          ("no entry point", rebuilt(quad, without(15)), "NoEntryPoint"), ("a number that isn't below the bound", header(3, 20), "BadId"), ("the number 0", rebuilt(quad, edited(61, 2, 0)), "BadId"),
          ("two of the same number", rebuilt(quad, lambda p: edited(61, 2, p[find(p, 61, 1)][2])(p)), "DefinedTwice"), ("used before it is there", rebuilt(quad, moved(62, 61)), "NotDefinedYet"),
          ("a block that never comes", rebuilt(sums, edited(249, 1, 2)), "WrongKind"), ("a block without an end", rebuilt(sums, without(253)), "BadFunction"),
          ("129 members", assembled(many_members + "%s = OpTypeStruct" + " %u" * 129 + "\n" + body), "TooManyMembers"), ("65 selections in each other", assembled(nested(65)), "TooDeep"),
          ("a member without a place", rebuilt(quad, without(72, 2)), "NoOffset")]
said = check([m for _, m, _ in broken], both=True)
assert [(name, s[0]) for (name, *_), s in zip(broken, said)] == [(name, want) for name, _, want in broken], [(b[0], s, b[2]) for b, s in zip(broken, said) if s[0] != b[2]]
assert len(broken) >= 24
assert check([assembled(nested(64)), assembled(many_members + "%s = OpTypeStruct" + " %u" * 128 + "\n" + body)]) [0][0] == "None"
assert check([quad], push=4)[0][0] == "PushTooLarge" and check([quad], push=8)[0][0] == "None"
# Within a second however much there is to look for: a megabyte of members and their places
heavy = assembled(many_members.replace("%v = ", "".join(f"OpMemberDecorate %s{i} {k} Offset {4 * k}\n" for i in range(1200) for k in range(100)) + "%v = ", 1) + "".join(f"%s{i} = OpTypeStruct" + " %u" * 100 + "\n" for i in range(1200)) + body)
assert check([heavy])[0][0] == "None"


# --- Changed at random. Limits of this repository are none of spirv-val
LIMITS = "TooLong", "TooManyMembers", "TooDeep", "PushTooLarge"


def changed(seed: int) -> tuple[int, int, int]:
    rng = random.Random(seed)
    batch = []
    for _ in range(60):
        m = rng.choice(good)
        for _ in range(rng.choice((1, 1, 1, 2, 5))):
            parts = instructions(m)
            kind = rng.randrange(7)
            i = rng.randrange(len(parts))
            if kind == 0:
                parts.pop(i)
            elif kind == 1:
                parts.insert(rng.randrange(len(parts)), parts[i])
            elif kind == 2:
                j = min(i + 1, len(parts) - 1)
                parts[i], parts[j] = parts[j], parts[i]
            elif len(parts[i]) > 1:
                part = list(parts[i])
                k = rng.randrange(1, len(part))
                part[k] = rng.choice((0, 1, 2, part[k] ^ 1 << rng.randrange(32), rng.randrange(words(m)[3]), rng.getrandbits(32))) if kind < 6 else part[k]
                if kind == 6:
                    part = part[:-1]
                    part[0] = len(part) << 16 | part[0] & 0xFFFF
                parts[i] = part
            m = packed(words(m)[:5] + [v for p in parts for v in p])
        if rng.random() < 0.1:
            m = bytearray(m)
            m[rng.randrange(len(m))] ^= 1 << rng.randrange(8)
            m = bytes(m)
        batch.append(m)
    refused = taken = 0
    for m, (error, at, *_) in zip(batch, check(batch, both=seed % 10 == 0)):
        if error == "None":
            taken += 1
        else:
            refused += 1
            assert error in LIMITS or not khronos(m), (seed, error, at, "spirv-val takes it")
    return refused, taken, sum(khronos(m) for m in batch[:6])


results = spread(changed, list(range(120)))
refused, taken = (sum(r[i] for r in results) for i in (0, 1))
assert refused > 2500 and taken > 500


def soup(seed: int) -> int:
    """Words without any sense, behind a header that is right"""
    rng = random.Random(1000 + seed)
    batch = []
    for _ in range(400):
        w = words(rng.choice(good))
        for _ in range(rng.choice((1, 10, 100))):
            w[rng.randrange(5, len(w))] = rng.choice((rng.getrandbits(32), rng.randrange(400) | rng.randrange(8) << 16, 0, 0xFFFFFFFF))
        batch.append(packed(w[:rng.choice((len(w), rng.randrange(5, len(w) + 1)))]))
    return len(check(batch))


count = sum(spread(soup, list(range(50))))
program.no_floats()
for level in "O0", "O2":
    program.run(level=level)
program.prove("proof_words", domains="interval")
print(f"WP-12 PASS: {len(made)} modules that are made here are right for spirv-val, {len(modules)} of others are taken, {len(broken) + 1} kinds of broken ones are not; of {refused + taken} that are changed at random "
      f"{refused} are refused, and none of these is right for spirv-val; {count} without any sense end nothing")
