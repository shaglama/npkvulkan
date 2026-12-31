#!/usr/bin/env python3
"""IR preparation and verdict for scripts/verify_nikos.sh.

prepare IN.ll OUT.ll ENTRY   make npkc's IR analyzable by NIKOS. With --run, a program to run instead
refresh IN.ll OUT.ll         what must not be there while LLVM still optimizes
lanes IN.ll OUT.ll           for a program with vectors: what LLVM's scalarizer leaves whole,
members IN.ll OUT.ll         in two steps
branches IN.ll OUT.ll        ask a branch's question where the branch is
name IN.ll OUT.ll            refuse undefined values, and keep the names of the others short
judge ...                    combine the domains' results and compare with the record
traps IN.ll CODES DB...      whether every other trap is proven to be out of reach

Three things in npkc's output stop NIKOS early, and what it cannot reach it
reports as "unreachable", which looks like a pass:

1. The slot that holds a `decreases` loop's previous measure is not written
   before the loop. LLVM turns it into `undef`, and NIKOS ends a path at the
   first operation on `undef`, so no loop body, and nothing after a loop, was
   analyzed. `prepare` gives each integer slot an unknown value instead: the
   result of an external call, which NIKOS lets be any value. Every value the
   slot can hold is covered. Each slot has its own function, so LLVM cannot
   assume that two unknown values are equal.
2. NIKOS does not know Nitpick's allocator. The definitions in HEAP state what
   runtime/npkrt.ll guarantees: never null, a trap for a bad size or when memory
   is exhausted, zeroed bytes from npk_buffer_new.
3. Nothing showed whether the analysis had reached the end of the harness.
   `prepare` puts an assertion that always holds on the harness's `pass 0i32`,
   and `judge` fails unless every domain reached it.

The rest makes up for what the interval domain cannot express. None of it
changes what the program computes. Where a stated relation is false, the program
would trap there, so tests/nikos_gate.py runs every test program in this form.

- The sum in the result of an overflow intrinsic is unknown to NIKOS, so a
  checked `i + 1` lost its range and with it every loop index. The sum becomes
  a plain `add nsw` at the start of the block that npkc enters only without
  overflow, where that is its exact value. LLVM's verifier refuses the IR if
  anything that this block does not dominate uses the sum.
- npkc guards an index with an unsigned comparison, from which NIKOS learns
  nothing about a signed value. `i < n` unsigned means `0 <= i < n` signed
  unless n is negative as a signed number. `state_guards` asks the signed
  questions instead, and NIKOS has to prove that the length is not negative.
  They are asked about a copy of the index that NIKOS takes for signed
  (`signed`), and the guarded address is computed from that copy. What NIKOS
  learns about a value it takes for unsigned, it learns about a temporary.
- In a slice that was cut from another at an unknown place, NIKOS knows where
  the slice can start and how long it can be, but not that both together stay
  within the first one: with 0 <= start <= 70 and length <= 70, an index could
  reach 139. So every slice (pointer, length) also gets the pointer it was
  first cut from and its start and stop there, counted in elements:
  pointer = root + start and length = stop - start. Local variables and
  parameters carry them along. A slice from anywhere else is its own root. An
  index i < length means start + i < stop, and a cut low..high means that the
  new stop, start + high, is not past the old one.
- What a comparison says about a value just loaded, NIKOS does not apply to the
  memory cell that it came from, and the next function loads it again. So
  `refresh` stores the value back behind the branch. LLVM would remove that.
- NIKOS takes `zeroinitializer` as the value of a struct for unknown contents,
  so after `pass S{}` nothing was known about the fields of the result, and a
  null slice could point anywhere. The same goes for a struct constant with the
  address of a string in it. `state_constants` makes both field by field. LLVM
  would turn that back into the constant, so `refresh` does it too.

NIKOS cannot read vectors. For a program that has some (the generated CPU kernels),
verify_nikos.sh puts all functions into the harness and lets LLVM's scalarizer
split every operation into its lanes. Three things keep it from that: `any()` and
`all()`, which see the lanes of a comparison as the bits of one number (`split_masks`);
a vector in memory that is indexed by a variable, which is an array then; and a
vector in a struct made on the spot (`split_members`). A comparison may end up far
from the branch it is for, and NIKOS learns nothing from such a branch. So
`near_branches` repeats it there.

NIKOS writes the operands of every check into its database as text: a value with
a debug name by that name, any other as the whole expression it was computed
from, with shared parts repeated. That text doubles with every step of a chain
that uses a value twice (a bit buffer that is shifted by what was read from it),
and the regular expression NIKOS matches it with recurses per character, so the
analyzer crashed on the Brotli decoder of npkcompress with 1 GiB of stack.
debugify names every value, and `name` removes what would change the analysis:

- A debug type overrides the type NIKOS infers from the uses of a value, and
  debugify calls everything unsigned. A size of 3 bits matches no value, and then
  NIKOS infers the type as it does without debug information.
- NIKOS uses a comparison as the condition of a branch only when nothing stands
  between the two, so an `i1` gets no name.

The record counts unproven places per function. A place is one instruction and
one kind of check, however many calling contexts reach it.
"""
import argparse
import collections
import json
import re
import sqlite3
import sys
from pathlib import Path

OK, WARNING, ERROR, UNREACHABLE = 0, 1, 2, 3  # checks.status
ASSERT = 3  # checks.kind (CheckKind::Assert)
MARK = "__ikos_assert"

CHECKED = re.compile(
    r"(?P<call>  (?P<pair>%\S+) = call \{ i\d+, i1 \} @llvm\.(?P<sign>[su])(?P<op>add|sub|mul)\.with\.overflow"
    r"\.(?P<type>i\d+)\(i\d+ (?P<a>\S+), i\d+ (?P<b>\S+)\)\n)"
    r"  (?P<value>%\S+) = extractvalue \{ i\d+, i1 \} (?P=pair), 0\n"
    r"(?P<branch>  (?P<flag>%\S+) = extractvalue \{ i\d+, i1 \} (?P=pair), 1\n"
    r"  br i1 (?P=flag), label %\S+, label %(?P<ok>\S+)\n)")

INDEX = re.compile(
    r"(?P<test>  (?P<flag>%\S+) = icmp ult i64 (?P<low>\S+), (?P<len>\S+)\n)"
    r"  br i1 (?P=flag), label %(?P<ok>idx\.ok\d*), label %(?P<trap>\S+)\n")
RANGE = re.compile(
    r"(?P<test>  (?P<x>%\S+) = icmp ule i64 (?P<low>\S+), (?P<high>\S+)\n"
    r"  (?P<y>%\S+) = icmp ule i64 (?P=high), (?P<len>\S+)\n  (?P<flag>%\S+) = and i1 (?P=x), (?P=y)\n)"
    r"  br i1 (?P=flag), label %(?P<ok>rng\.ok\d*), label %(?P<trap>\S+)\n")

NAME = r"%[\w.$]+"
SLICE = r"\{ ptr, i64 \}"
PLACE = (("root", "ptr"), ("start", "i64"), ("stop", "i64"))
DEFINE = re.compile(r'^(?P<head>define [^@\n]*)(?P<name>@(?:"[^"]+"|[\w.$]+))\((?P<params>.*?)\)(?P<rest>[^()\n]*\{)$', re.M)
CALL = re.compile(r'^(?P<head>  (?:%[\w.$]+ = )?call [^@\n]*)(?P<name>@(?:"[^"]+"|[\w.$]+))\((?P<args>.*)\)(?P<rest>[^()\n]*)$', re.M)

HEAP = """
declare ptr @malloc(i64)
declare ptr @realloc(ptr, i64)
define internal void @nikos.check_size(i64 %n) {
  %bad = icmp ugt i64 %n, 140737488355328
  br i1 %bad, label %badreq, label %ok
badreq:
  call void @npk_trap(i32 -4104)
  unreachable
ok:
  ret void
}
define internal ptr @nikos.nonnull(ptr %p) {
  %null = icmp eq ptr %p, null
  br i1 %null, label %oom, label %ok
oom:
  call void @npk_trap(i32 -4103)
  unreachable
ok:
  ret ptr %p
}
define ptr @npk_alloc(i64 %n) {
  call void @nikos.check_size(i64 %n)
  %p = call ptr @malloc(i64 %n)
  %q = call ptr @nikos.nonnull(ptr %p)
  ret ptr %q
}
define ptr @npk_alloc_managed(i64 %n) {
  %p = call ptr @npk_alloc(i64 %n)
  ret ptr %p
}
define ptr @npk_ralloc(ptr %old, i64 %n) {
  call void @nikos.check_size(i64 %n)
  %p = call ptr @realloc(ptr %old, i64 %n)
  %q = call ptr @nikos.nonnull(ptr %p)
  ret ptr %q
}
define { { ptr, i64, i64 }, i32 } @npk_buffer_new(i64 %n) {
entry:
  %some = icmp sgt i64 %n, 0
  br i1 %some, label %make, label %empty
make:
  %p = call ptr @npk_alloc(i64 %n)
  call void @llvm.memset.p0.i64(ptr %p, i8 0, i64 %n, i1 false)
  %b0 = insertvalue { { ptr, i64, i64 }, i32 } zeroinitializer, ptr %p, 0, 0
  %b1 = insertvalue { { ptr, i64, i64 }, i32 } %b0, i64 %n, 0, 1
  %b2 = insertvalue { { ptr, i64, i64 }, i32 } %b1, i64 %n, 0, 2
  ret { { ptr, i64, i64 }, i32 } %b2
empty:
  ret { { ptr, i64, i64 }, i32 } zeroinitializer
}
"""


def die(message: str) -> None:
    sys.exit(f"[verify_nikos] FAIL: {message}")


def expose_sums(text: str) -> str:
    """Defines the value of each checked +, - and * in its no-overflow block."""
    def rewrite(match: re.Match) -> str:
        function, sums = match[0], {}

        def take(m: re.Match) -> str:
            sums[m["ok"]] = f"  {m['value']} = {m['op']} n{m['sign']}w {m['type']} {m['a']}, {m['b']}\n"
            return m["call"] + m["branch"]

        moved = CHECKED.sub(take, function)
        entries = collections.Counter(re.findall(r"label %([\w.]+)", moved))
        placed = 0

        def put(m: re.Match) -> str:
            nonlocal placed
            if m[1] not in sums:
                return m[0]
            placed += entries[m[1]] == 1
            return m[0] + sums[m[1]]

        moved = re.sub(r"^([\w.]+):.*\n", put, moved, flags=re.M)
        if placed != len(re.findall(r" = call [^\n]*\.with\.overflow\.", function)):
            die("an overflow check is not in the form nikos_gate.py knows")
        return moved

    return re.sub(r"^define .*?^}$", rewrite, text, flags=re.M | re.S)


def signed(name: str, value: str) -> tuple[str, list[str]]:
    """A copy of `value` under `name`. `refresh` makes it one that NIKOS takes for signed."""
    return (name, [f"  {name} = call i64 @nikos.signed(i64 {value})"]) if "%" in value else (value, [])


def chain(ok: str, trap: str, length: str, steps: list) -> str:
    """The way from a guard that passed to its block `ok`, instead of npkc's one branch.

    A step is a relation that holds because the guard passed, or a line that
    defines a value.
    """
    lines = [f"  br label %{ok}.0"]
    if not length.isdigit():
        lines = [f"  %{ok}.neg = icmp slt i64 {length}, 0", f"  br i1 %{ok}.neg, label %{ok}.minus, label %{ok}.0",
                 f"{ok}.minus:", f"  call void @{MARK}(i32 0)", f"  br label %{trap}"]
    lines.append(f"{ok}.0:")
    count = 0
    for step in steps:
        if isinstance(step, str):
            lines.append(step)
        elif "%" in step[0] + step[2]:
            count += 1
            # llvm.sideeffect does nothing, but LLVM does not move it, so it cannot
            # join this branch with the one before into an `or`, from which NIKOS
            # learns nothing.
            lines += ["  call void @llvm.sideeffect()", f"  %{ok}.true{count} = icmp {step[1]} i64 {step[0]}, {step[2]}",
                      f"  br i1 %{ok}.true{count}, label %{ok}.{count}, label %{trap}", f"{ok}.{count}:"]
    return "\n".join([*lines, f"  br label %{ok}"]) + "\n"


class Slices:
    """Where each slice of a function lies in the one it was first cut from."""

    def __init__(self, function: str, traced: set[str]):
        self.head = DEFINE.match(function)
        self.traced = traced
        self.part = {m[1]: (m[2], m[3]) for m in re.finditer(rf"^  ({NAME}) = extractvalue {SLICE} ({NAME}), ([01])$", function, re.M)}
        self.made = {}  # (pointer, length) -> the slice that is made of them
        for m in re.finditer(rf"^  ({NAME}) = insertvalue {SLICE} zeroinitializer, ptr (\S+), 0\n"
                             rf"  ({NAME}) = insertvalue {SLICE} \1, i64 (\S+), 1$", function, re.M):
            self.made[m[2], m[4]] = m[3]
        self.place = {v: (p, "0", n) for (p, n), v in self.made.items()}
        self.loaded = set()  # from a variable, together with their places
        # Variables that are only loaded and stored as a whole.
        variables = set(re.findall(rf"^  ({NAME}) = alloca {SLICE}$", function, re.M))
        whole = re.compile(rf"  (?:{NAME} = load {SLICE}|store {SLICE} [^,]+), ptr {NAME}$|  {NAME} = alloca {SLICE}$")
        for line in function.splitlines():
            if not whole.match(line):
                variables -= set(re.findall(NAME, line))
        self.variables = variables

    def where(self, v: str) -> tuple[str, str, str]:
        """Root, start and stop of a slice, as operands."""
        if v == "zeroinitializer":
            return "null", "0", "0"
        if not re.fullmatch(NAME, v):
            die(f"a slice is not in a form nikos_gate.py knows: {v}")
        return self.place.setdefault(v, (f"{v}.root", f"{v}.start", f"{v}.stop"))

    def carry(self, line: str) -> list[str]:
        """The line, with the places of the slices in it carried along."""
        m = re.match(rf"  ({NAME}) = alloca {SLICE}$", line)
        if m and m[1] in self.variables:
            return [line] + [f"  {m[1]}.{name} = alloca {kind}" for name, kind in PLACE]
        m = re.match(rf"  ({NAME}) = load {SLICE}, ptr ({NAME})$", line)
        if m and m[2] in self.variables:
            self.loaded.add(m[1])
            return [line] + [f"  {m[1]}.{name} = load {kind}, ptr {m[2]}.{name}" for name, kind in PLACE]
        m = re.match(rf"  store {SLICE} (.+), ptr ({NAME})$", line)
        if m and m[2] in self.variables:
            return [line] + [f"  store {kind} {at}, ptr {m[2]}.{name}" for (name, kind), at in zip(PLACE, self.where(m[1]))]
        m = CALL.match(line)
        if m and m["name"] in self.traced:
            extra = [f"{kind} {at}" for v in arguments(m["args"]) for (_, kind), at in zip(PLACE, self.where(v))]
            line = f"{m['head']}{m['name']}({', '.join([m['args'], *extra])}){m['rest']}"
        return [line]

    def own(self, line: str) -> list[str]:
        """The line. If it defines a slice from elsewhere whose place was asked for, that too."""
        m = re.match(rf"  ({NAME}) = ", line)
        if m and m[1] not in self.loaded and self.place.get(m[1], ("",))[0] == f"{m[1]}.root":
            return [line, *own_root(m[1])]
        return [line]

    def parameters(self) -> tuple[str, list[str]]:
        """The first line of the function, and what has to follow its first label."""
        slices = arguments(self.head["params"])
        if self.head["name"] not in self.traced:
            return self.head[0], [line for v in slices for line in own_root(v)]
        extra = [f"{kind} {v}.{name}" for v in slices for name, kind in PLACE]
        return f"{self.head['head']}{self.head['name']}({', '.join([self.head['params'], *extra])}){self.head['rest']}", []


def arguments(text: str) -> list[str]:
    """The slices in a list of parameters or arguments."""
    return re.findall(rf"{SLICE} (\{{.*?\}}|[^ ,]+)", text)


def own_root(v: str) -> list[str]:
    return [f"  {v}.root = extractvalue {{ ptr, i64 }} {v}, 0", f"  {v}.start = add i64 0, 0",
            f"  {v}.stop = extractvalue {{ ptr, i64 }} {v}, 1"]


def state_function(function: str, traced: set[str]) -> str:
    slices = Slices(function, traced)
    addresses = {}  # block behind a guard -> [(base, index, new form)]
    lengths = set()

    def cut(m: re.Match) -> str:
        """base[low..high]"""
        ok, low, high, length = m["ok"], m["low"], m["high"], m["len"]
        made = re.search(rf"^{re.escape(ok)}:\n  ({NAME}) = getelementptr .+, ptr (\S+), i64 {re.escape(low)}\n"
                         rf"  ({NAME}) = sub i64 {re.escape(high)}, {re.escape(low)}\n", function, re.M)
        if not made:
            die(f"a range guard is not in the form nikos_gate.py knows: {ok}")
        pointer, base, n = made.groups()
        root, start, stop = base, "0", length
        of = slices.part.get(base, ("",))[0]
        if of and slices.part.get(length) == (of, "1"):
            root, start, stop = slices.where(of)
        if (pointer, n) in slices.made:
            slices.place[slices.made[pointer, n]] = (root, f"%{ok}.start", f"%{ok}.stop")
        addresses[ok] = [(base, low, rf"\1\2, ptr {root}, i64 %{ok}.start")]
        lengths.add(f"  {n} = sub i64 {high}, {low}")
        low, first = signed(f"%{ok}.low", low)
        high, second = signed(f"%{ok}.high", high)
        return m["test"] + chain(ok, m["trap"], length, [
            *first, *second, ("0", "sle", low), (high, "sle", length), (low, "sle", high),
            f"  %{ok}.start = add nsw i64 {start}, {low}", f"  %{ok}.stop = add nsw i64 {start}, {high}",
            (f"%{ok}.stop", "sle", stop), ("0", "sle", f"%{ok}.start"), (f"%{ok}.start", "sle", f"%{ok}.stop"),
            f"  {n} = sub nsw i64 {high}, {low}", ("0", "sle", n), (n, "sle", length)])

    def index(m: re.Match) -> str:
        """base[low]"""
        ok, low, length = m["ok"], m["low"], m["len"]
        at, steps = signed(f"%{ok}.index", low)
        steps += [("0", "sle", at), (at, "slt", length)]
        addresses[ok] = [(None, low, rf"\1\2, ptr \3, \4i64 {at}")]
        of, which = slices.part.get(length, ("", ""))
        if which == "1" and slices.where(of)[1] != "0":
            root, start, stop = slices.where(of)
            steps += [f"  %{ok}.at = add nsw i64 {start}, {at}", (f"%{ok}.at", "slt", stop), ("0", "sle", f"%{ok}.at")]
            # [1 x T]: with the same type, LLVM would reuse the address of the cut, from before the relations.
            form = rf"\1[1 x \2], ptr {root}, i64 %{ok}.at"
            addresses[ok] = [(base, low, form) for base, whose in slices.part.items() if whose == (of, "0")] + addresses[ok]
        return m["test"] + chain(ok, m["trap"], length, steps) if "%" in low + length else m[0]

    # Outer cuts first: a cut has to know the place of the slice that it cuts.
    body = INDEX.sub(index, RANGE.sub(cut, function))

    def address(line: str, known: list) -> str:
        """The same address, computed from the values that the relations are about."""
        m = re.match(rf"(  {NAME} = getelementptr )(.+), ptr (\S+), (i64 0, )?i64 (\S+)$", line)
        for base, index, form in known if m else ():
            if m[5] == index and base in (None, m[3]):
                return m.expand(form)
        return line

    out, known, (first, entry) = [], [], slices.parameters()
    for line in [first, *body.splitlines()[1:]]:
        label = re.match(r"([\w.]+):", line)
        if label:
            known = addresses.get(label[1], [])
            out += [line, *entry]
            entry = []
        elif line not in lengths:
            out += slices.carry(address(line, known))
    return "\n".join(line for one in out for line in slices.own(one))


def state_guards(text: str, entry: str) -> str:
    """Restates npkc's bounds guards in terms that the interval domain can use."""
    # A function that is called through a pointer, or from outside, keeps its parameters.
    other = CALL.sub(lambda m: m["head"].replace("@", "") + m["args"], re.sub(r"^define .*$", "", text, flags=re.M))
    kept = set(re.findall(r'@(?:"[^"]+"|[\w.$]+)', other)) | {"@main", f"@{entry}", f'@"{entry}"'}
    traced = {m["name"] for m in DEFINE.finditer(text) if arguments(m["params"])} - kept
    return re.sub(r"^define .*?^}$", lambda m: state_function(m[0], traced), text, flags=re.M | re.S)


# What stands for NIKOS in a prepared program that is run.
RUN = """
define void @__ikos_assert(i32 %holds) {
  %bad = icmp eq i32 %holds, 0
  br i1 %bad, label %fail, label %ok
fail:
  call void @npk_trap(i32 -9999)
  unreachable
ok:
  ret void
}
"""


def prepare(source: Path, target: Path, entry: str, run: bool) -> None:
    modelled = set(re.findall(r"^define (?!internal)[^@]*@([\w.]+)\(", HEAP, re.M))
    text = source.read_text()
    heap = [] if run else [name for name in modelled if re.search(rf"^declare [^@]*@{name}\(", text, re.M)]
    if heap and set(heap) != modelled:
        die(f"npkc declares only {sorted(heap)} of the allocator entries modelled in nikos_gate.py")
    out, unknown, marks, function = [], [], 0, ""
    for line in text.splitlines(keepends=True):
        declared = re.match(r"declare [^@]*@([\w.]+)\(", line)
        if heap and declared and declared[1] in modelled:
            continue
        if line.startswith("define"):
            function = re.search(r'@"?([^"(]+)"?\(', line)[1]
        out.append(line)
        slot = re.match(r"  (%\S+) = alloca (i\d+)(?:, align \d+)?\s*$", line)
        if slot:
            name = f"nikos.unknown.{len(unknown)}"
            unknown.append(f"define {slot[2]} @{name}() {{\n  ret {slot[2]} 77\n}}\n" if run else
                           f"declare {slot[2]} @{name}() nounwind willreturn memory(none)\n")
            out.append(f"  %{name} = call {slot[2]} @{name}()\n  store {slot[2]} %{name}, ptr {slot[1]}\n")
        elif function == entry and re.search(r"= insertvalue \{ i32, i32 \} zeroinitializer, i32 0, 0\s*$", line):
            marks += 1
            out.append(f"  call void @{MARK}(i32 1)\n")
    if marks != 1 and not run:
        die(f"{entry} needs exactly one `pass 0i32` (its last statement), found {marks}")
    out += ["\n", *unknown, RUN if run else f"declare void @{MARK}(i32)\n", "declare void @llvm.sideeffect()\n",
            "declare i64 @nikos.signed(i64) nounwind willreturn memory(none)\n"]
    if heap:
        out.append(HEAP)
        if not re.search(r"^declare [^@]*@llvm\.memset\.p0\.i64\(", text, re.M):
            out.append("declare void @llvm.memset.p0.i64(ptr, i8, i64, i1)\n")
    text = "".join(out)
    # A call of a name that is spelled in another way than its definition would end the analysis there without a word.
    known = set(re.findall(r'^(?:define|declare) [^@\n]*(@(?:"[^"]+"|[\w.$]+))\(', text, re.M))
    lost = {m["name"] for m in CALL.finditer(text)} - known
    if lost:
        die(f"calls of functions that are not in the program: {sorted(lost)[:5]}")
    target.write_text(state_guards(expose_sums(text), entry))


KEEPS_MEMORY = re.compile(r"@(?:llvm\.(?:[us](?:add|sub|mul)\.with\.overflow|[us](?:min|max)|fsh[lr]|ct[lt]z|ctpop|sideeffect)\.?|nikos\.unknown\.)")


def store_back(function: str) -> str:
    """Behind a branch on a value that was just loaded, stores it back where it came from.

    Only for a constant place in a variable or behind a parameter, and only
    while nothing can have written to memory since the load.
    """
    lines = function.splitlines()
    fixed = set(re.findall(rf"\bptr (?:[a-z][\w()]* )*({NAME})", DEFINE.match(lines[0])["params"]))
    block, blocks, before = "", {"": []}, {"": []}  # the entry block may have no label
    for line in lines[1:-1]:
        m = re.match(r"([\w.$]+):(?: *; preds = (.*))?$", line)
        if m:
            block = m[1]
            blocks[block], before[block] = [], (m[2] or "").replace("%", "").split(", ")
        elif line:
            blocks[block].append(line)
            m = re.match(rf"  ({NAME}) = (?:alloca |getelementptr (?:\w+ )*?\S.*, ptr ({NAME})(?:, i\d+ \d+)+$)", line)
            if m and (m[2] is None or m[2] in fixed):
                fixed.add(m[1])

    loaded = {}  # block -> {value: (type of what was loaded, its address, fields down to the value)} at its end
    learned = {}  # (block, successor) -> the values that its branch compares

    def scan(block: str, now: dict) -> None:
        compared = {}
        for line in blocks[block]:
            load = re.match(rf"  ({NAME}) = load (.+), ptr ({NAME}), align \d+$", line)
            field = re.match(rf"  ({NAME}) = extractvalue .+ ({NAME}), (\d+(?:, \d+)*)$", line)
            test = re.match(rf"  ({NAME}) = icmp \w+ (\S+) (\S+), (\S+)$", line)
            branch = re.match(rf"  br i1 ({NAME}), label %(\S+), label %(\S+)$", line)
            if load and load[3] in fixed:
                now[load[1]] = (load[2], load[3], ())
            elif field and field[2] in now:
                whole, address, fields = now[field[2]]
                now[field[1]] = (whole, address, (*fields, *field[3].split(", ")))
            elif test:
                compared[test[1]] = test[2], (test[3], test[4])
            elif branch and branch[1] in compared:
                kind, values = compared[branch[1]]
                for successor in branch[2], branch[3]:
                    learned[block, successor] = [(kind, v, *now[v]) for v in dict.fromkeys(values) if v in now]
            elif re.search(r"\b(?:store|call|atomicrmw|cmpxchg|fence)\b", line) and not KEEPS_MEMORY.search(line):
                now.clear()
        loaded[block] = now

    for block in blocks:
        way = [block]  # back to a block that more than one block leads to
        while way[-1] not in loaded and len(before[way[-1]]) == 1 and before[way[-1]][0] in blocks and before[way[-1]][0] not in way:
            way.append(before[way[-1]][0])
        for at in reversed(way):
            if at not in loaded:
                scan(at, dict(loaded.get(before[at][0], {})) if len(before[at]) == 1 else {})

    out, count = [lines[0]], 0
    for block, body in blocks.items():
        out += [f"{block}:"] if block else []
        if len(before[block]) == 1:  # so it has no phi
            for kind, value, whole, address, fields in learned.get((before[block][0], block), ()):
                if fields:
                    count += 1
                    out.append(f"  %nikos.cell.{count} = getelementptr {whole}, ptr {address}, i32 0" + "".join(f", i32 {f}" for f in fields))
                    address = f"%nikos.cell.{count}"
                out.append(f"  store {kind} {value}, ptr {address}")
        out += body
    return "\n".join([*out, "}"])


UNKNOWN = re.compile(r"zeroinitializer|[{,] ptr @")


def matching_end(text: str, at: int, open_ch: str, close_ch: str) -> int:
    """Where the delimiter `open_ch` opened at `at` is closed by `close_ch`."""
    depth = 0
    for m in re.compile(rf"[{re.escape(open_ch + close_ch)}]").finditer(text, at):
        depth += 1 if m[0] == open_ch else -1
        if depth == 0:
            return m.end()
    die(f"delimiters {open_ch}{close_ch} do not match: {text[at:at + 160]}")


def end_of(text: str, at: int) -> int:
    """Where the braces that open at `at` are closed."""
    return matching_end(text, at, "{", "}")


def struct_at(text: str, at: int) -> int:
    """The end of the struct type at this place, 0 if there is none."""
    named = re.compile(r'%(?:"[^"]+"|[\w.$]+)').match(text, at)
    return named.end() if named else end_of(text, at) if text.startswith("{", at) else 0


def scalar_end(text: str, at: int) -> int:
    """Where a scalar in a struct constant ends. An address inside a global has commas in its parentheses."""
    depth = 0
    for m in re.compile(r"[()]|,| }").finditer(text, at):
        if depth == 0 and m[0] in (",", " }"):
            return m.start()
        depth += {"(": 1, ")": -1}.get(m[0], 0)
    die(f"a struct constant does not end: {text[at:at + 160]}")


def value_at(text: str, at: int) -> int:
    """The end of the struct constant at this place, 0 if NIKOS knows what it holds."""
    end = at + len("zeroinitializer") if text.startswith("zeroinitializer", at) else end_of(text, at) if text.startswith("{", at) else 0
    return end if UNKNOWN.search(text[at:end]) else 0


def scalars(kind: str, value: str, types: dict[str, str], way: str = "") -> list[str] | None:
    """The scalars of a struct constant, as insertvalue wants them. None if there is something else in it."""
    body = types.get(kind, kind)
    if not body.startswith("{"):
        value = {"ptr": "null"}.get(kind, "0") if value == "zeroinitializer" else value
        return [f"{kind} {value}{way}"] if re.fullmatch(r"i\d+|ptr", kind) else None
    found, at, field = [], 2, 0
    inner = 2 if value != "zeroinitializer" else 0      # behind "{ "
    while at < len(body) - 1:
        end = struct_at(body, at) or re.compile(r"[^,}]*?(?= *[,}])").match(body, at).end()
        part, given = body[at:end], "zeroinitializer"
        if inner:
            inner += len(part) + 1
            stop = value_at(value, inner) or (end_of(value, inner) if value[inner] == "{" else scalar_end(value, inner))
            given, inner = value[inner:stop], stop + 2
        more = scalars(part, given, types, f"{way}, {field}")
        if more is None:
            return None
        found += more
        at, field = end + 2, field + 1
    return found


def state_constants(function: str, types: dict[str, str]) -> str:
    """Makes each struct constant that NIKOS does not know field by field, at the start of the function."""
    made, chains = {}, []

    def name(kind: str, value: str) -> str:
        if (kind, value) not in made:
            parts, last = scalars(kind, value, types), "zeroinitializer"
            for i, part in enumerate(parts or ()):
                this = f"%nikos.constant.{len(made)}" + (f".{i}" if i < len(parts) - 1 else "")
                chains.append(f"  {this} = insertvalue {kind} {last}, {part}")
                last = this
            made[kind, value] = last if parts else value
        return made[kind, value]

    def rewrite(line: str) -> str:
        out, at = "", 0
        phi = re.match(rf"  {NAME} = phi ", line)
        if phi:
            end = struct_at(line, phi.end())
            if not end:
                return line
            kind, at = line[phi.end():end], end
            out = line[:end]
        # In `insertvalue`, only what is inserted: a chain of them may start from zero.
        skip = re.match(rf"  {NAME} = insertvalue ", line)
        if skip:
            depth, pos = 0, skip.end()
            while pos < len(line):
                ch = line[pos]
                if ch in "{[(":
                    depth += 1
                elif ch in "}])":
                    depth -= 1
                elif ch == "," and depth == 0:
                    break
                pos += 1
            at = pos
            out = line[:at]
        while at < len(line):
            if phi:
                start = line.find("[ ", at)
                if start < 0:
                    break
                out, at = out + line[at:start + 2], start + 2
                end = value_at(line, at)
                if end:
                    out, at = out + name(kind, line[at:end]), end
                else:
                    at = max(at, line.index(", %", end_of(line, at) if line[at] == "{" else at))
                    out += line[start + 2:at]
                continue
            # Array types `[N x T]` and constant array literals `[T c0, ...]` cannot contain local SSA names.
            if line[at] == "[":
                end = matching_end(line, at, "[", "]")
                out, at = out + line[at:end], end
                continue
            end = struct_at(line, at)
            stop = value_at(line, end + 1) if end and line[end:end + 1] == " " else 0
            if stop:
                kind = line[at:end]
                out, at = f"{out}{kind} {name(kind, line[end + 1:stop])}", stop
            elif end:
                out, at = out + line[at:end], end
            else:
                out, at = out + line[at], at + 1
        return out + line[at:]

    head, *lines = [rewrite(line) if UNKNOWN.search(line) else line for line in function.split("\n")]
    at = 1 if re.match(r"[\w.$]+:", lines[0]) else 0
    return "\n".join([head, *lines[:at], *chains, *lines[at:]])


def refresh(source: Path, target: Path) -> None:
    text = re.sub(r"= call i64 @nikos\.signed\(i64 (\S+)\)", r"= add nsw i64 \1, 0", source.read_text())
    # `freeze` gives back its operand. LLVM adds it where that might be poison, which npkc's IR never is, and NIKOS doesn't know it.
    text = re.sub(r"= freeze (i\d+) (\S+?)(?=,|$)", r"= add \1 \2, 0", text, flags=re.M)
    text = re.sub(r"= freeze ptr (\S+?)(?=,|$)", r"= getelementptr i8, ptr \1, i64 0", text, flags=re.M)
    types = {m[1]: m[2] for m in re.finditer(r"^(%\S+|%\"[^\"]+\") = type (.*)$", text, re.M)}
    target.write_text(re.sub(r"^define .*?^}$", lambda m: state_constants(store_back(m[0]), types), text, flags=re.M | re.S))


def field_of_constant(m: re.Match) -> str:
    kind, value = m[2].split(", ")[int(m[3])].split()
    return f"{m[1]}add {kind} {value}, {'false' if kind == 'i1' else 0}"


def name_values(source: Path, target: Path) -> None:
    text = re.sub(r"^ +#dbg_value\(i1 .*\n", "", source.read_text(), flags=re.M)
    # A field of a constant written in place. NIKOS crashes on it.
    text = re.sub(r"^(  \S+ = )extractvalue \{ i\d+(?:, i\d+)* \} \{ (i\d+ [-\w]+(?:, i\d+ [-\w]+)*) \}, (\d+)(?=,|$)", field_of_constant, text, flags=re.M)
    # An insertvalue may start from poison: it fills an aggregate field by field.
    left = [line.strip() for line in text.splitlines()
            if re.match(r"  .*\b(undef|poison)\b", line) and "= insertvalue " not in line]
    if left:
        die(f"{len(left)} uses of an undefined value left, NIKOS would stop there. First: {left[0][:160]}")
    target.write_text(re.sub(r'^(!\d+ = !DIBasicType\(name: "ty\d+", size: )\d+', r"\g<1>3", text, flags=re.M))


def split_masks(source: Path, target: Path) -> None:
    """`%r = bitcast <n x i1> %v to in` lane by lane."""
    def bits(m: re.Match) -> str:
        r, n, v = m[1], int(m[2]), m[3]
        out = [f"  {r}.lane{k} = extractelement <{n} x i1> {v}, i64 {k}\n  {r}.bit{k} = zext i1 {r}.lane{k} to i32" for k in range(n)]
        out += [f"  {r}.at{k} = shl i32 {r}.bit{k}, {k}\n  {r}.or{k} = or i32 {r}.{f'or{k - 1}' if k > 1 else 'bit0'}, {r}.at{k}" for k in range(1, n)]
        return "\n".join([*out, f"  {r} = trunc i32 {r}.or{n - 1} to i{n}"])
    target.write_text(re.sub(rf"^  ({NAME}) = bitcast <(\d+) x i1> ({NAME}) to i\2$", bits, source.read_text(), flags=re.M))


def split_members(source: Path, target: Path) -> None:
    text = source.read_text()
    in_memory = re.compile(r"<(\d+) x (i\d+)>")
    text = re.sub(r"^  \S+ = (?:alloca|getelementptr) .*$", lambda m: in_memory.sub(r"[\1 x \2]", m[0]), text, flags=re.M)
    made = {m[1]: (m[2], m[3]) for m in re.finditer(
        rf"^  ({NAME}) = insertvalue \S+ (?:zeroinitializer|poison|undef), (\[\d+ x <\d+ x i\d+>\]) ({NAME}), 0$", text, re.M)}

    def member(m: re.Match) -> str:
        return f"  {m[1]} = extractvalue {made[m[2]][0]} {made[m[2]][1]}, {m[3]}" if m[2] in made else m[0]
    target.write_text(re.sub(rf"^  ({NAME}) = extractvalue \S+ ({NAME}), 0, (\d+)$", member, text, flags=re.M))


def near_branches(source: Path, target: Path) -> None:
    def function(text: str) -> str:
        questions = dict(re.findall(rf"^  ({NAME}) = (icmp .*)$", text, re.M))
        count = 0

        def ask(m: re.Match) -> str:
            nonlocal count
            if m[1] not in questions:
                return m[0]
            count += 1
            return f"  %nikos.again.{count} = {questions[m[1]]}\n  br i1 %nikos.again.{count},"
        return re.sub(rf"^  br i1 ({NAME}),", ask, text, flags=re.M)

    text = "".join(function(part) if part.startswith("define") else part for part in re.split(r"(?m)^(?=define )", source.read_text()))
    left = re.findall(r"^  .*<\d+ x (?:i\d+|float|double)>.*$", text, re.M)
    if left:
        die(f"{len(left)} vectors left, which NIKOS cannot read. First: {left[0].strip()[:160]}")
    target.write_text(text)


def check_traps(source: Path, codes: str, databases: list[Path]) -> None:
    """Every `npk_trap` but those with one of `codes` is proven to be out of reach."""
    text = source.read_text()
    lines = {m[1]: int(m[2]) for m in re.finditer(r"^(!\d+) = !DILocation\(line: (\d+)", text, re.M)}
    sites = {lines[m[2]]: int(m[1]) for m in re.finditer(r"call [^\n]*@npk_trap\(i32 (-?\d+)[^\n]*!dbg (!\d+)", text)}
    dead = set()
    for path in databases:
        found = collections.defaultdict(set)
        for (_, _, line, _), statuses in load(path).items():
            found[line] |= set(statuses)
        dead |= {line for line in sites if found.get(line) == {UNREACHABLE}}
    allowed = {-int(code) for code in codes.split(",") if code}
    counts = collections.Counter(code for line, code in sites.items() if line not in dead)
    bad = {code: n for code, n in counts.items() if code not in allowed}
    if bad:
        die(f"not proven to be out of reach: {', '.join(f'{n} traps {code}' for code, n in sorted(bad.items()))}")
    print(f"[verify_nikos] {len(dead)} of {len(sites)} traps are out of reach, for every input; left: {', '.join(f'{n} of code {code}' for code, n in sorted(counts.items())) or 'none'}")


def load(path: Path) -> dict:
    """{(function, kind, line, calling context): [status, ...]}

    A line is one instruction: verify_nikos.sh numbers them with debugify.
    NIKOS's own statement numbers follow the order in which a run first reports
    them, so they differ between domains.
    """
    db = sqlite3.connect(path)
    if db.execute("SELECT COUNT(*) FROM statements WHERE COALESCE(line, 0) = 0").fetchone()[0]:
        die("an instruction has no line number, so the domains' checks cannot be matched")
    parents = {i: (line, parent) for i, line, parent in db.execute(
        "SELECT x.id, s.line, x.parent_id FROM call_contexts x LEFT JOIN statements s ON s.id = x.call_id")}

    def calls(context):
        path = []
        while context in parents:
            line, context = parents[context]
            path.append(line)
        return tuple(path)

    checks = collections.defaultdict(list)
    for function, line, kind, context, status in db.execute(
        "SELECT f.name, s.line, c.kind, c.call_context_id, c.status FROM checks c"
        " JOIN statements s ON s.id = c.statement_id JOIN functions f ON f.id = s.function_id"
    ):
        if status not in (OK, WARNING, ERROR, UNREACHABLE):
            die(f"unknown NIKOS check status {status}")
        checks[function, kind, line, calls(context)].append(status)
    return checks


def reached_end(path: Path, entry: str) -> bool:
    db = sqlite3.connect(path)
    return db.execute(
        "SELECT COUNT(*) FROM checks c JOIN statements s ON s.id = c.statement_id"
        " JOIN functions f ON f.id = s.function_id WHERE f.name = ? AND c.status = ? AND c.kind = ?",
        (entry, OK, ASSERT)).fetchone()[0] > 0


def judge(args: argparse.Namespace) -> None:
    runs = dict(item.split("=", 1) for item in args.results)
    results = {domain: load(Path(path)) for domain, path in runs.items()}
    for domain, path in runs.items():
        if not reached_end(Path(path), args.entry):
            die(f"{args.name} ({domain}): the analysis never reached the harness's `pass 0i32`, so it proves nothing after the point where it stopped")
    # Every domain over-approximates the same bitcode, so what one proves holds.
    # A domain that proves a call unreachable does not enter the callee and makes
    # no checks there. A missing check counts as proven only under such a call.
    checks = set().union(*results.values())
    dead_lines = {}
    for domain, result in results.items():
        lines = collections.defaultdict(list)
        for (_, _, line, context), statuses in result.items():
            lines[line, context] += statuses
        dead_lines[domain] = {at for at, statuses in lines.items() if set(statuses) == {UNREACHABLE}}

    def proven(domain, check):
        statuses, context = results[domain].get(check), check[3]
        if statuses is not None:
            return all(s in (OK, UNREACHABLE) for s in statuses)
        return any((line, context[i + 1:]) in dead_lines[domain] for i, line in enumerate(context))

    errors, unproven, open_checks = [], collections.defaultdict(set), 0
    for check in checks:
        if any(proven(domain, check) for domain in results):
            continue
        function, kind, line = check[:3]
        # state_guards asserts that a length is not negative where it is, so NIKOS
        # calls the assertion a definite error even if it only cannot exclude that.
        if kind != ASSERT and any(ERROR in result.get(check, ()) for result in results.values()):
            errors.append(function)
        open_checks += 1
        unproven[function].add((kind, line))
    if errors:
        die(f"{args.name}: {len(errors)} definite errors, in {', '.join(sorted(set(errors)))}")

    sites = {function: len(found) for function, found in sorted(unproven.items())}
    record = json.loads(args.record_file.read_text())
    if args.record:
        entry = {"domains": list(runs), "unproven": sites}
        if sites or args.name in record or len(runs) == 1:
            record[args.name] = entry
        args.record_file.write_text(json.dumps(dict(sorted(record.items())), indent=2) + "\n")
    allowed = record.get(args.name, {}).get("unproven", {})
    new = [f"{function}: {count} (recorded {allowed.get(function, 0)})"
           for function, count in sites.items() if count > allowed.get(function, 0)]
    if new:
        die(f"{args.name}: more unproven places than {args.record_file.name} records: {'; '.join(new)}")

    reached = {c[0] for c in checks if any(OK in r.get(c, ()) for r in results.values())}
    dead = sum(any(set(r.get(c, ())) == {UNREACHABLE} for r in results.values()) for c in checks)
    head = f"[verify_nikos] {args.entry} ({' + '.join(runs)}): "
    tail = f"{len(checks)} checks in {len(reached)} functions, {dead} of them unreachable, 0 errors"
    if not sites:
        print(f"{head}The program is SAFE on this entry point: {tail}, 0 unproven")
    else:
        print(f"{head}no definite error, NOT fully proven: {tail}, {open_checks} unproven at {sum(sites.values())} places in {len(sites)} functions")
    if sum(allowed.values()) > sum(sites.values()) or set(allowed) - set(sites):
        print(f"[verify_nikos] {args.name}: fewer unproven places than recorded. Update with scripts/verify_nikos.sh --record")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("prepare")
    p.add_argument("source", type=Path)
    p.add_argument("target", type=Path)
    p.add_argument("entry")
    p.add_argument("--run", action="store_true")
    for command in ("refresh", "name", "lanes", "members", "branches"):
        n = commands.add_parser(command)
        n.add_argument("source", type=Path)
        n.add_argument("target", type=Path)
    j = commands.add_parser("judge")
    j.add_argument("--record", action="store_true")
    j.add_argument("record_file", type=Path)
    j.add_argument("name")
    j.add_argument("entry")
    j.add_argument("results", nargs="+", metavar="DOMAIN=DB")
    t = commands.add_parser("traps")
    t.add_argument("source", type=Path)
    t.add_argument("codes")
    t.add_argument("databases", nargs="+", type=Path, metavar="DB")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.source, args.target, args.entry, args.run)
    elif args.command == "traps":
        check_traps(args.source, args.codes, args.databases)
    elif args.command != "judge":
        {"refresh": refresh, "name": name_values, "lanes": split_masks, "members": split_members, "branches": near_branches}[args.command](args.source, args.target)
    else:
        judge(args)


if __name__ == "__main__":
    main()
