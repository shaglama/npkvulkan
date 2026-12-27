#!/usr/bin/env bash
# Verifies every Phase-0 seed in src/seed/: compile with `npkc --extra-picky=no-wildx`, link the way Nitpick's INSTALL.md
# section 5 does (opt/llc/ld.lld, no clang), run at -O0 and through `opt -O2`, and analyse the IR with NIKOS.
#
#   scripts/verify_seed.sh                  NIKOS is skipped, out loud, when it is not installed
#   scripts/verify_seed.sh --require-nikos  a missing NIKOS is a failure (use this in CI and before landing)
#
# Tools come from the environment, else from PATH, else from where INSTALL.md puts them:
#   NPKC, NPKRT (npkrt.o), LLVM_BIN (a directory with opt, llc and ld.lld 20.1.x), IKOS_PP, IKOS_ANALYZER
#
# WHAT A PASS MEANS. Each seed's `nikos_proof_harness` calls the seed's functions with fixed arguments, so a pass says those
# calls return the expected values and NIKOS finds no out-of-bounds access, null dereference or division by zero on those
# paths. It is not a proof for every input: NIKOS does not model Nitpick's own traps (IntOverflow, ShiftRange, ...).
# For that, discharge `npkc --obligations DIR` with Z3.
set -euo pipefail

die() { echo "[verify_seed] FAIL: $*" >&2; exit 1; }
find_tool() { # NAME FALLBACK...
  local n="$1" p; shift
  if p="$(command -v "$n" 2>/dev/null)"; then echo "$p"; return 0; fi
  for p in "$@"; do if [[ -x "$p" ]]; then echo "$p"; return 0; fi; done
  return 1
}

REQUIRE_NIKOS=0
case "${1:-}" in
  "") ;;
  --require-nikos) REQUIRE_NIKOS=1 ;;
  *) die "usage: scripts/verify_seed.sh [--require-nikos]" ;;
esac

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NPKC="${NPKC:-$(find_tool npkc "$HOME/.local/bin/npkc")}" || die "npkc not found: install Nitpick (its INSTALL.md) or set NPKC"
[[ -x "$NPKC" ]] || die "NPKC=$NPKC is not executable"
if [[ -z "${NPKRT:-}" ]]; then
  NPKRT="$HOME/.local/lib/nitpick/npkrt.o"
  [[ -f "$NPKRT" ]] || NPKRT="$(dirname "$NPKC")/npkrt.o" # an uninstalled compiler tree: build/npkc beside build/npkrt.o
fi
[[ -f "$NPKRT" ]] || die "npkrt.o not found: set NPKRT"
LLVM_BIN="${LLVM_BIN:-/usr/lib/llvm-20/bin}"
OPT="$(PATH="$LLVM_BIN:$PATH" find_tool opt)" || die "opt not found: set LLVM_BIN"
LLC="$(PATH="$LLVM_BIN:$PATH" find_tool llc)" || die "llc not found: set LLVM_BIN"
LLD="$(PATH="$LLVM_BIN:$PATH" find_tool ld.lld)" || die "ld.lld not found: set LLVM_BIN"
LLVM_VERSION="$("$LLC" --version)"
[[ "$LLVM_VERSION" == *"LLVM version 20.1."* ]] || die "$LLC is not LLVM 20.1.x (nitpick.toml pins 20.1.8)"

NIKOS=1
IKOS_PP="${IKOS_PP:-$(find_tool ikos-pp "$HOME/.local/bin/ikos-pp" || true)}"
IKOS_ANALYZER="${IKOS_ANALYZER:-$(find_tool ikos-analyzer "$HOME/.local/bin/ikos-analyzer" || true)}"
if [[ ! -x "$IKOS_PP" || ! -x "$IKOS_ANALYZER" ]]; then
  [[ "$REQUIRE_NIKOS" == 0 ]] || die "ikos-pp / ikos-analyzer not found: set IKOS_PP and IKOS_ANALYZER"
  NIKOS=0
fi

WORK_TMP="$(mktemp -d)"
trap 'rm -rf "$WORK_TMP"' EXIT

run() { # LABEL PROGRAM
  local rc=0
  "$2" || rc=$?
  [[ "$rc" == 0 ]] || die "$1 exited $rc (a harness step number, or a failsafe code >= 91)"
}

shopt -s nullglob
seeds=("$REPO_DIR"/src/seed/*.npk)
[[ ${#seeds[@]} -gt 0 ]] || die "no seeds in src/seed/"

for seed in "${seeds[@]}"; do
  base="$(basename "$seed" .npk)"
  out="$WORK_TMP/$base"
  "$NPKC" --extra-picky=no-wildx "$seed" -o "$out.ll" || die "$base does not compile"
  "$LLC" -O0 -filetype=obj -relocation-model=static "$out.ll" -o "$out.O0.o"
  "$LLD" -static -o "$out.O0" "$out.O0.o" "$NPKRT"
  "$OPT" -O2 -S "$out.ll" -o "$out.O2.ll"
  "$LLC" -O2 -filetype=obj -relocation-model=static "$out.O2.ll" -o "$out.O2.o"
  "$LLD" -static -o "$out.O2" "$out.O2.o" "$NPKRT"
  run "$base -O0" "$out.O0"
  run "$base -O2" "$out.O2"
  echo "[verify_seed] $base: exit 0 at -O0 and -O2"

  [[ "$NIKOS" == 1 ]] || continue
  entry="$(sed -nE 's/^define .*@"?([A-Za-z0-9_$.:]*nikos_proof_harness)"?\(.*/\1/p' "$out.ll" | head -n 1)"
  [[ -n "$entry" ]] || die "$base has no nikos_proof_harness"
  "$OPT" -passes="sroa,early-cse,correlated-propagation" "$out.ll" -o "$out.sroa.bc"
  "$IKOS_PP" -opt=basic "$out.sroa.bc" -o "$out.pp.bc"
  "$IKOS_ANALYZER" -d=var-pack-dbm-congruence -a=boa -a=dbz -a=nullity -a=prover --entry-points="$entry" "$out.pp.bc" -o "$out.db" >"$out.ikos.log" 2>&1 \
    || { tail -n 20 "$out.ikos.log" >&2; die "ikos-analyzer failed on $base"; }
  # checks.status: 0 ok, 1 warning, 2 error, 3 unreachable
  read -r ok unreachable bad < <(python3 -I - "$out.db" <<'PY'
import sqlite3, sys
q = sqlite3.connect(sys.argv[1]).execute
n = dict(q("SELECT status, COUNT(*) FROM checks GROUP BY status").fetchall())
print(n.get(0, 0), n.get(3, 0), sum(v for k, v in n.items() if k not in (0, 3)))
PY
)
  [[ "$bad" == 0 && "$ok" -gt 0 ]] || die "NIKOS on $base: $bad warnings or errors, $ok ok"
  echo "[verify_seed] $base: NIKOS safe on the harness: $((ok + unreachable)) checks, $ok ok, $unreachable unreachable, 0 warnings, 0 errors"
done

if [[ "$NIKOS" == 1 ]]; then
  echo "[verify_seed] PASS: ${#seeds[@]} seed(s) in $(basename "$REPO_DIR")"
else
  echo "[verify_seed] PASS WITHOUT NIKOS (not installed): ${#seeds[@]} seed(s) in $(basename "$REPO_DIR") compile and run; static analysis was NOT run"
fi
