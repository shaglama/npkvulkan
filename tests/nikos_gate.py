#!/usr/bin/env python3
"""Controls for scripts/verify_nikos.sh: planted faults it must report, and correct twins it must accept.
Then the seed and every test program run with its IR rewritten as the gate rewrites it (see npkc_prepared.py).

Each program has the shape npkc emits for a `decreases` loop: the slot for the
previous measure is read, under a first-iteration flag, before it was written.
NIKOS stops there unless the gate prepares the IR, and everything after it then
counts as unreachable. Nitpick traps before a bad access, so the faults have to
be written in LLVM IR. The checked sum, the two guards and the slices have npkc's
shape as well, because the gate adds to the IR what they guarantee.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/verify_nikos.sh"

PROGRAM = """
%npk.control.Range = type {{ i64, i64 }}
%npk.control.State = type {{ i64, %npk.control.Range, {{ ptr, i64 }} }}

@npk.control.word = constant [8 x i8] c"question"

declare void @npk_trap(i32)
declare ptr @npk_alloc(i64)
declare ptr @npk_alloc_managed(i64)
declare ptr @npk_ralloc(ptr, i64)
declare {{ {{ ptr, i64, i64 }}, i32 }} @npk_buffer_new(i64)
declare {{ i64, i1 }} @llvm.sadd.with.overflow.i64(i64, i64)
declare i64 @any(i32)

define {{ i32, i32 }} @npk.control.nikos_proof_harness() {{
entry:
  %i = alloca i64
  %previous = alloca i64
  %seen = alloca i8
  %slice = alloca {{ ptr, i64 }}
  %bytes = alloca [8 x i8]
  store [8 x i8] zeroinitializer, ptr %bytes
  %block = call ptr @npk_alloc_managed(i64 8)
  %made = call {{ {{ ptr, i64, i64 }}, i32 }} @npk_buffer_new(i64 8)
  %buffer = extractvalue {{ {{ ptr, i64, i64 }}, i32 }} %made, 0, 0
  store i64 0, ptr %i
  store i8 0, ptr %seen
  br label %head
head:
  %n = load i64, ptr %i
  %more = icmp slt i64 %n, 8
  br i1 %more, label %body, label %done
body:
  %measure = sub i64 8, %n
  %was = load i8, ptr %seen
  %first = icmp eq i8 %was, 0
  %last = load i64, ptr %previous
  %less = icmp slt i64 %measure, %last
  %good = or i1 %first, %less
  br i1 %good, label %keep, label %bad
bad:
  call void @npk_trap(i32 -4119)
  unreachable
keep:
  store i64 %measure, ptr %previous
  store i8 1, ptr %seen
  {inside}
  {step}
  store i64 %next, ptr %i
  br label %head
done:
  {after}
  %r0 = insertvalue {{ i32, i32 }} zeroinitializer, i32 0, 0
  %r1 = insertvalue {{ i32, i32 }} %r0, i32 0, 1
  ret {{ i32, i32 }} %r1
}}

define void @npk.control.put({{ ptr, i64 }} %a0, i64 %a1) {{
entry:
  %t0 = alloca {{ ptr, i64 }}
  store {{ ptr, i64 }} %a0, ptr %t0
  %t1 = load {{ ptr, i64 }}, ptr %t0
  %t2 = extractvalue {{ ptr, i64 }} %t1, 0
  %t3 = extractvalue {{ ptr, i64 }} %t1, 1
  %t4 = icmp ult i64 %a1, %t3
  br i1 %t4, label %idx.ok1, label %idx.oob2
idx.oob2:
  call void @npk_trap(i32 -4099)
  unreachable
idx.ok1:
  %t5 = getelementptr i8, ptr %t2, i64 %a1
  store i8 1, ptr %t5
  ret void
}}

define {{ {{ ptr, i64 }}, i32 }} @npk.control.same({{ ptr, i64 }} %a0) {{
entry:
  %r0 = insertvalue {{ {{ ptr, i64 }}, i32 }} zeroinitializer, {{ ptr, i64 }} %a0, 0
  %r1 = insertvalue {{ {{ ptr, i64 }}, i32 }} %r0, i32 0, 1
  ret {{ {{ ptr, i64 }}, i32 }} %r1
}}

define %npk.control.State @npk.control.fresh() {{
entry:
  ret %npk.control.State zeroinitializer
}}

define i64 @npk.control.total(%npk.control.State %a0) {{
entry:
  %t0 = extractvalue %npk.control.State %a0, 0
  %t1 = extractvalue %npk.control.State %a0, 1, 1
  %t2 = extractvalue %npk.control.State %a0, 2, 1
  %t3 = add i64 %t0, %t1
  %t4 = add i64 %t3, %t2
  ret i64 %t4
}}

define i64 @npk.control.total_at(ptr %a0) {{
entry:
  %t0 = load %npk.control.State, ptr %a0
  %t1 = call i64 @npk.control.total(%npk.control.State %t0)
  ret i64 %t1
}}

define void @npk.control.set(ptr %a0, i64 %a1) {{
entry:
  store i64 %a1, ptr %a0
  ret void
}}

define void @npk.control.replace(ptr %a0, {{ ptr, i64 }} %a1) {{
entry:
  store {{ ptr, i64 }} %a1, ptr %a0
  ret void
}}

define void @npk.control.unguarded(ptr %a0, ptr %a1) {{
entry:
  %t0 = load i64, ptr %a1
  %t1 = getelementptr i8, ptr %a0, i64 %t0
  store i8 1, ptr %t1
  ret void
}}
"""


def store(base: str, offset: str, name: str) -> str:
    return f"%{name} = getelementptr i8, ptr %{base}, i64 {offset}\n  store i8 1, ptr %{name}"


def guarded(test: str, offset: str, kind: str = "idx") -> str:
    """A store at `offset` that npkc's guard lets through when `test` sets %ok."""
    return f"""%a = call i64 @any(i32 0)
  %b = call i64 @any(i32 1)
  {test}
  br i1 %ok, label %{kind}.ok7, label %{kind}.oob8
{kind}.oob8:
  call void @npk_trap(i32 -4099)
  unreachable
{kind}.ok7:
  {store("bytes", offset, "g")}"""


def cut(n: int, base: str, length: str, low: str = "", high: str = "", inside: str = "") -> str:
    """%s<n> = base[low..high], as npkc writes it. Without low and high, unknown ones."""
    unknown = "" if low else f"%low{n} = call i64 @any(i32 {n})\n  %high{n} = call i64 @any(i32 {n + 10})\n  "
    low, high = low or f"%low{n}", high or f"%high{n}"
    return f"""{unknown}%x{n} = icmp ule i64 {low}, {high}
  %y{n} = icmp ule i64 {high}, {length}
  %z{n} = and i1 %x{n}, %y{n}
  br i1 %z{n}, label %rng.ok{n}, label %rng.oob{n}
rng.oob{n}:
  call void @npk_trap(i32 -4099)
  unreachable
rng.ok{n}:
  %p{n} = getelementptr i8, ptr {base}, i64 {low}
  %n{n} = sub i64 {high}, {low}
  {inside}%f{n} = insertvalue {{ ptr, i64 }} zeroinitializer, ptr %p{n}, 0
  %s{n} = insertvalue {{ ptr, i64 }} %f{n}, i64 %n{n}, 1
  """


def recut(n: int, of: str) -> str:
    """%s<n> = an unknown part of the slice `of`."""
    return f"%base{n} = extractvalue {{ ptr, i64 }} {of}, 0\n  %len{n} = extractvalue {{ ptr, i64 }} {of}, 1\n  " + cut(n, f"%base{n}", f"%len{n}")


def put(slice: str) -> str:
    """Through a call, at an unknown index that passes the guard there."""
    return f"%at = call i64 @any(i32 7)\n  call void @npk.control.put({{ ptr, i64 }} {slice}, i64 %at)"


def either(first: str, second: str) -> str:
    """%s9 = one of two slices, from a variable."""
    return f"""store {{ ptr, i64 }} {first}, ptr %slice
  %which = call i64 @any(i32 8)
  %swap = icmp eq i64 %which, 0
  br i1 %swap, label %other, label %join
other:
  store {{ ptr, i64 }} {second}, ptr %slice
  br label %join
join:
  %s9 = load {{ ptr, i64 }}, ptr %slice
  """


def returned(slice: str) -> str:
    return f"%back = call {{ {{ ptr, i64 }}, i32 }} @npk.control.same({{ ptr, i64 }} {slice})\n  " \
           "%s8 = extractvalue { { ptr, i64 }, i32 } %back, 0\n  "


def reloaded(between: str = "") -> str:
    """Tests a value from memory, and a call then loads it again to use it as an index."""
    return f"""%new = call i64 @any(i32 0)
  %low4 = and i64 %new, 15
  call void @npk.control.set(ptr %i, i64 %low4)
  %e = load i64, ptr %i
  {between}%fits = icmp slt i64 %e, 8
  br i1 %fits, label %good_index, label %bad
good_index:
  call void @npk.control.unguarded(ptr %buffer, ptr %i)"""


def zeros(way: str, offset: int) -> str:
    """A store at `offset` plus the sum of the fields of a struct that is all zero."""
    state, one = "%npk.control.State", "{ i64 1, %npk.control.Range zeroinitializer, { ptr, i64 } zeroinitializer }"
    total = f"%total = call i64 @npk.control.total({state} "
    code = {
        "argument": total + "zeroinitializer)",
        "part": total + one + ")",
        "returned": f"%z = call {state} @npk.control.fresh()\n  {total}%z)",
        "stored": f"%state = call ptr @npk_alloc(i64 40)\n  store {state} zeroinitializer, ptr %state\n  "
                  "%total = call i64 @npk.control.total_at(ptr %state)",
        "inserted": f"%z = insertvalue {{ i32, {state} }} undef, {state} zeroinitializer, 1\n  "
                    f"%z1 = extractvalue {{ i32, {state} }} %z, 1\n  {total}%z1)",
        "variable": f"%which = call i64 @any(i32 8)\n  %swap = icmp eq i64 %which, 0\n  br i1 %swap, label %other, label %join\n"
                    f"other:\n  call void @npk.control.set(ptr %i, i64 0)\n  br label %join\n"
                    f"join:\n  %z = phi {state} [ zeroinitializer, %done ], [ {one}, %other ]\n  {total}%z)"}[way]
    return f"{code}\n  %at = add i64 %total, {offset}\n  {store('buffer', '%at', 'q')}"


def string(offset: int, start: str = "@npk.control.word") -> str:
    """Loads a byte of a string from a variable, as the derived `to_string` makes it."""
    text = f"{{ {{ ptr, i64 }} {{ ptr {start}, i64 %d }}, i32 0 }}"
    return f"""%which = call i64 @any(i32 8)
  %swap = icmp eq i64 %which, 0
  br i1 %swap, label %other, label %join
other:
  call void @npk.control.set(ptr %i, i64 0)
  br label %join
join:
  %z = phi {{ {{ ptr, i64 }}, i32 }} [ {text % 8}, %done ], [ {text % 7}, %other ]
  %chars = extractvalue {{ {{ ptr, i64 }}, i32 }} %z, 0, 0
  %at = getelementptr i8, ptr %chars, i64 {offset}
  %char = load i8, ptr %at
  %code = zext i8 %char to i64
  call void @npk.control.set(ptr %i, i64 %code)"""


STEP = "%next = add i64 %n, 1"
CHECKED = """%sum = call { i64, i1 } @llvm.sadd.with.overflow.i64(i64 %n, i64 1)
  %next = extractvalue { i64, i1 } %sum, 0
  %over = extractvalue { i64, i1 } %sum, 1
  br i1 %over, label %ovf.trap2, label %ovf.ok3
ovf.trap2:
  call void @npk_trap(i32 -4110)
  unreachable
ovf.ok3:"""
# The length is at most 8 but can be negative, and then an index of any size passes the guard.
SIGNED_LENGTH = """%short = icmp sle i64 %b, 8
  br i1 %short, label %fine, label %long
long:
  call void @npk_trap(i32 -1)
  unreachable
fine:
  %ok = icmp ult i64 %a, %b"""

# A table entry at an index that has 2^20 terms when it is written out in full.
CHAIN = "%v0 = call i64 @any(i32 0)\n  " + "".join(
    f"%s{i} = lshr i64 %v{i}, 1\n  %v{i + 1} = xor i64 %v{i}, %s{i}\n  " for i in range(20)) + """%low = and i64 %v20, 7
  %at = getelementptr i8, ptr %bytes, i64 %low
  %entry8 = load i8, ptr %at
  %entry64 = zext i8 %entry8 to i64
  """

# An index from the third of four lanes.
def lanes(most: int) -> str:
    return (f"%x = call i64 @any(i32 0)\n  %v0 = insertelement <4 x i64> zeroinitializer, i64 %x, i64 2\n  %v1 = and <4 x i64> %v0, splat (i64 {most})\n  "
            "%k = extractelement <4 x i64> %v1, i64 2\n  " + store("buffer", "%k", "q"))


SAFE, ERROR, UNPROVEN, NO_END = "The program is SAFE", "definite errors, in npk.control", "more unproven places", "never reached"
IN_LOOP = store("bytes", "%n", "p")
CONTROLS = {
    # name: (code in the loop, code after the loop, loop step, expected verdict)
    "correct": (IN_LOOP, store("block", "7", "q") + "\n  " + store("buffer", "7", "r"), STEP, SAFE),
    "after_loop": (IN_LOOP, store("bytes", "8", "q"), STEP, ERROR),
    # In a buffer: sroa deletes a store past the end of a stack array that nothing reads.
    "in_loop": (store("buffer", "8", "p"), "", STEP, ERROR),
    "one_too_many": ("%m = add i64 %n, 1\n  " + store("bytes", "%m", "p"), "", STEP, UNPROVEN),
    "heap": (IN_LOOP, store("block", "8", "q"), STEP, ERROR),
    "buffer": (IN_LOOP, store("buffer", "8", "q"), STEP, ERROR),
    "lanes": ("", lanes(7), STEP, SAFE),
    "lanes_fault": ("", lanes(15), STEP, UNPROVEN),
    "endless": (IN_LOOP, "", "%next = add i64 %n, 0", NO_END),
    "checked_sum": (IN_LOOP, "", CHECKED, SAFE),
    "checked_sum_fault": (IN_LOOP, "%e = load i64, ptr %i\n  " + store("buffer", "%e", "q"), CHECKED, ERROR),
    "sum_after_overflow": (IN_LOOP, "", CHECKED.replace("i32 -4110)", "i32 -4110)\n  store i64 %next, ptr %i"), "does not dominate"),
    "sum_other_entry": (IN_LOOP, "", CHECKED.replace("  unreachable", "  br label %ovf.ok3"), "not in the form"),
    "sum_flag_unused": (IN_LOOP, "", CHECKED.replace("i1 %over", "i1 %more"), "not in the form"),
    "index": (IN_LOOP, guarded("%ok = icmp ult i64 %a, 8", "%a"), STEP, SAFE),
    "index_fault": (IN_LOOP, guarded("%ok = icmp ult i64 %a, 9", "%a"), STEP, UNPROVEN),
    "index_negative_length": (IN_LOOP, guarded("%ok = icmp ult i64 %a, -1", "%a"), STEP, NO_END),
    "index_signed_length": (IN_LOOP, guarded(SIGNED_LENGTH, "%a"), STEP, UNPROVEN),
    "long_expression": (IN_LOOP, CHAIN + "%in = and i64 %entry64, 7\n  " + store("buffer", "%in", "q"), STEP, SAFE),
    "long_expression_fault": (IN_LOOP, CHAIN + "%past = and i64 %entry64, 15\n  " + store("buffer", "%past", "q"), STEP, UNPROVEN),
    "range_low": (IN_LOOP, cut(1, "%bytes", "7", inside=store("p1", "0", "g") + "\n  "), STEP, SAFE),
    "range_high": (IN_LOOP, cut(1, "%bytes", "7", inside=store("bytes", "%high1", "g") + "\n  "), STEP, SAFE),
    "range_fault": (IN_LOOP, cut(1, "%bytes", "8", inside=store("p1", "0", "g") + "\n  "), STEP, UNPROVEN),
    "range_negative_length": (IN_LOOP, cut(1, "%bytes", "-1", inside=store("p1", "0", "g") + "\n  "), STEP, NO_END),
    "range_other_form": (IN_LOOP, cut(1, "%bytes", "7").replace("ptr %bytes, i64 %low1", "ptr %bytes, i64 %high1"), STEP, "not in the form"),
    # Start and length of a part are both unknown, and only together they stay below 8.
    "slice": (IN_LOOP, cut(1, "%buffer", "8") + put("%s1"), STEP, SAFE),
    "slice_fault": (IN_LOOP, cut(1, "%buffer", "9") + put("%s1"), STEP, UNPROVEN),
    "slice_part": (IN_LOOP, cut(1, "%buffer", "8") + recut(2, "%s1") + put("%s2"), STEP, SAFE),
    "slice_part_fault": (IN_LOOP, cut(1, "%buffer", "9") + recut(2, "%s1") + put("%s2"), STEP, UNPROVEN),
    "slice_variable": (IN_LOOP, cut(1, "%buffer", "8") + cut(2, "%block", "8") + either("%s1", "%s2") + put("%s9"), STEP, SAFE),
    "slice_variable_fault": (IN_LOOP, cut(1, "%buffer", "8") + cut(2, "%block", "9") + either("%s1", "%s2") + put("%s9"), STEP, UNPROVEN),
    # A variable that is also written through a pointer.
    "slice_replaced_fault": (IN_LOOP, cut(1, "%buffer", "8") + cut(2, "%block", "9") + "store { ptr, i64 } %s1, ptr %slice\n  "
                             "call void @npk.control.replace(ptr %slice, { ptr, i64 } %s2)\n  %s9 = load { ptr, i64 }, ptr %slice\n  "
                             + put("%s9"), STEP, UNPROVEN),
    "slice_returned": (IN_LOOP, cut(1, "%buffer", "8", "0", "8") + returned("%s1") + put("%s8"), STEP, SAFE),
    "slice_returned_fault": (IN_LOOP, cut(1, "%buffer", "9", "0", "9") + returned("%s1") + put("%s8"), STEP, UNPROVEN),
    "reloaded": (IN_LOOP, reloaded(), STEP, SAFE),
    "reloaded_changed": (IN_LOOP, reloaded("call void @npk.control.set(ptr %i, i64 9)\n  "), STEP, ERROR),
    # Array constant containing a struct zeroinitializer must not inject a local SSA name inside `[...]`.
    "array_struct_const": (
        IN_LOOP,
        "%arr0 = insertvalue [2 x %npk.control.Range] [%npk.control.Range { i64 1, i64 2 }, %npk.control.Range zeroinitializer], %npk.control.Range { i64 3, i64 4 }, 1\n  "
        "%arr1 = extractvalue [2 x %npk.control.Range] %arr0, 0, 0\n  "
        + store("buffer", "%arr1", "qa"),
        STEP,
        SAFE,
    ),
}
INSIDE = "getelementptr inbounds nuw (i8, ptr @npk.control.word, i64 3)"
CONTROLS |= {"string": (IN_LOOP, string(7), STEP, SAFE), "string_fault": (IN_LOOP, string(8), STEP, ERROR),
             "string_inside": (IN_LOOP, string(4, INSIDE), STEP, SAFE), "string_inside_fault": (IN_LOOP, string(5, INSIDE), STEP, ERROR)}
for way, most, fault in (("argument", 7, ERROR), ("part", 6, ERROR), ("returned", 7, ERROR), ("stored", 7, ERROR), ("inserted", 7, ERROR),
                         ("variable", 6, UNPROVEN)):
    CONTROLS[f"zeros_{way}"] = (IN_LOOP, zeros(way, most), STEP, SAFE)
    CONTROLS[f"zeros_{way}_fault"] = (IN_LOOP, zeros(way, most + 1), STEP, fault)


def run(work: Path, name: str, ir: str, record: str = "{}") -> subprocess.CompletedProcess:
    folder = work / name
    folder.mkdir()
    (folder / "control.ll").write_text(ir)
    (folder / "record.json").write_text(record)
    return subprocess.run([SCRIPT, folder / "control.ll"], text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          env={**os.environ, "NIKOS_RECORD": str(folder / "record.json")})


def run_prepared(program: Path, work: Path) -> None:
    real_npkc = os.environ.get("NPKC") or shutil.which("npkc") or str(Path.home() / ".local/bin/npkc")
    subprocess.run([ROOT / "scripts/build.sh", "-o", work / program.stem, program], check=True, capture_output=True,
                   env={**os.environ, "REAL_NPKC": real_npkc, "NPKC": str(ROOT / "tests/npkc_prepared.py")})
    for level in "O0", "O2":
        result = subprocess.run([work / program.stem / f"{program.stem}.{level}"], capture_output=True, stdin=subprocess.DEVNULL)
        assert result.returncode == 0, f"{program.stem}.{level} rewritten for NIKOS: exit code {result.returncode}, {result.stderr[:300]}"


def check_rewrites() -> None:
    """What LLVM leaves behind only now and then, so that no control can ask for it: NIKOS knows no `freeze`, and crashes on a field
    of a constant."""
    text = "  %a = freeze i64 %n\n  %b = extractvalue { i8, i32, i1 } { i8 -1, i32 7, i1 true }, 1, !dbg !7\n  %c = freeze ptr %p\n"
    want = "  %a = add i64 %n, 0\n  %b = add i32 7, 0, !dbg !7\n  %c = getelementptr i8, ptr %p, i64 0\n"
    with tempfile.TemporaryDirectory() as tmp:
        steps = [Path(tmp) / name for name in ("a.ll", "b.ll", "c.ll")]
        steps[0].write_text(text)
        for command, source, target in zip(("refresh", "name"), steps, steps[1:]):
            subprocess.run([sys.executable, "-B", "-I", ROOT / "scripts/nikos_gate.py", command, source, target], check=True)
        assert steps[2].read_text() == want, steps[2].read_text()


def main() -> None:
    check_rewrites()
    programs = {name: PROGRAM.format(inside=c[0], after=c[1], step=c[2]) for name, c in CONTROLS.items()}
    one = '{"control": {"domains": ["interval"], "unproven": {"npk.control.nikos_proof_harness": %d}}}'
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(4) as pool:
        work = Path(tmp)
        runs = {name: pool.submit(run, work, name, ir) for name, ir in programs.items()}
        # A recorded place is accepted, but never called SAFE. A definite error is never accepted.
        runs["recorded"] = pool.submit(run, work, "recorded", programs["one_too_many"], one % 1)
        runs["recorded_error"] = pool.submit(run, work, "recorded_error", programs["after_loop"], one % 9)
        no_end = programs["correct"].replace("zeroinitializer, i32 0, 0\n", "zeroinitializer, i32 3, 0\n")
        runs["no_pass_0"] = pool.submit(run, work, "no_pass_0", no_end)
        expected = {name: c[3] for name, c in CONTROLS.items()}
        expected |= {"recorded": "NOT fully proven", "recorded_error": ERROR, "no_pass_0": "exactly one `pass 0i32`"}
        wrong = []
        for name, want in expected.items():
            result = runs[name].result()
            passes = want in (SAFE, "NOT fully proven")
            if (result.returncode == 0) != passes or want not in result.stdout or (want != SAFE and SAFE in result.stdout):
                wrong.append(f"{name}: expected {want!r}, got:\n{result.stdout}")
    assert not wrong, "\n".join(wrong)
    print(f"NIKOS gate: {len(expected)} controls, planted faults in and after loops, on the stack, on the heap,"
          " behind guards, in slices and in lanes, are reported")
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(6) as pool:
        sources = [*(ROOT / "src/seed").glob("*.npk"), *(ROOT / "tests").glob("wp*.npk")]
        programs = sorted(path for path in sources if "func:main" in path.read_text())
        for _ in pool.map(lambda program: run_prepared(program, Path(tmp)), programs):
            pass
    print(f"NIKOS gate PASS: {len(programs)} program(s) run as before in the form that the gate gives them")


if __name__ == "__main__":
    main()
