#!/usr/bin/env bash
# scripts/verify_seed.sh [--require-nikos]  (required in CI and before landing)
# Tools: NPKC, NPKRT, LLVM_BIN, IKOS_PP, IKOS_ANALYZER. See build.sh and
# verify_nikos.sh. The harness exercises fixed arguments (the symbolic proof
# entry `nikos_symbolic_seed_harness` covers arbitrary inputs). NIKOS does not
# model Nitpick's own traps (IntOverflow, etc.); discharge `npkc --obligations`.
set -euo pipefail
die() { echo "[verify_seed] FAIL: $*" >&2; exit 1; }
[[ $# == 0 || ( $# == 1 && "$1" == --require-nikos ) ]] || die "usage: scripts/verify_seed.sh [--require-nikos]"
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$PATH:$HOME/.local/bin"
nikos=1
if ! command -v "${IKOS_PP:-ikos-pp}" >/dev/null || ! command -v "${IKOS_ANALYZER:-ikos-analyzer}" >/dev/null; then
  [[ $# == 0 ]] || die "ikos-pp / ikos-analyzer not found: set IKOS_PP and IKOS_ANALYZER"
  nikos=0
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
shopt -s nullglob
seeds=("$repo"/src/seed/*.npk)
(( ${#seeds[@]} > 0 )) || die "no seeds in src/seed/"

for seed in "${seeds[@]}"; do
  out="$("$repo/scripts/build.sh" -o "$work" "$seed")"
  base="$(basename "$out")"
  for level in O0 O2; do
    "$out.$level" || die "$base -$level exited $? (harness step or failsafe code)"
  done
  echo "[verify_seed] $base: exit 0 at -O0 and -O2"
  if (( nikos )); then
    "$repo/scripts/verify_nikos.sh" --seed "$out.ll"
  fi
done

if (( nikos )); then
  echo "[verify_seed] PASS: ${#seeds[@]} seed(s) in $(basename "$repo")"
else
  echo "[verify_seed] PASS WITHOUT NIKOS (not installed): ${#seeds[@]} seed(s) in $(basename "$repo") compile and run; static analysis was NOT run"
fi
