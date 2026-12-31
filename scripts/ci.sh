#!/usr/bin/env bash
# scripts/ci.sh [--part K/N]
#
# Every gate of npkvulkan: the Phase-0 seed, the proof gate, and one suite for each work package. What a suite checks is
# written at its top. --part 2/4 runs every fourth step, beginning with the second: several machines share the work.
#
# Nitpick has to be checked out next to this repository, for its library and the driver SDK. NIKOS is needed too: where it is not installed, as on hosted runners,
# NPKVULKAN_ALLOW_NO_NIKOS=1 leaves the proofs out and says so; everything else runs.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

part=1 parts=1
if (( $# > 0 )); then
    [[ $# == 2 && "$1" == --part && "$2" =~ ^([1-9])/([1-9])$ ]] && (( BASH_REMATCH[1] <= BASH_REMATCH[2] )) || {
        echo "usage: scripts/ci.sh [--part K/N]" >&2
        exit 2
    }
    part="${BASH_REMATCH[1]}" parts="${BASH_REMATCH[2]}"
fi

for sibling in nitpick; do
    [[ -d "../$sibling/lib" && -d "../$sibling/sdk" ]] || {
        echo "[ci] FAIL: ../$sibling is missing: git clone https://github.com/alternative-intelligence-cp/$sibling next to this repository" >&2
        exit 1
    }
done

has_nikos=0
if command -v "${IKOS_PP:-ikos-pp}" >/dev/null 2>&1 && command -v "${IKOS_ANALYZER:-ikos-analyzer}" >/dev/null 2>&1; then
    has_nikos=1
elif [[ "${NPKVULKAN_ALLOW_NO_NIKOS:-0}" != "1" ]]; then
    echo "[ci] FAIL: ikos-pp / ikos-analyzer not found (set NPKVULKAN_ALLOW_NO_NIKOS=1 to do without the proofs)" >&2
    exit 1
fi

count=0 ran=0
step() { # label, command...
    count=$((count + 1))
    (( (count - 1) % parts == part - 1 )) || return 0
    echo "=== [$count] $1 ==="
    shift
    "$@"
    ran=$((ran + 1))
}

if (( has_nikos )); then
    step "Phase-0 seed (AT-VK-01, AT-VK-03)" bash scripts/verify_seed.sh --require-nikos
    step "the proof gate finds planted faults" python3 -B tests/nikos_gate.py
else
    step "Phase-0 seed (AT-VK-01), without NIKOS" bash scripts/verify_seed.sh
fi
step "the blueprint and the code agree" python3 -B tests/check_npkvulkan_plan.py
step "WP-08 places in GPU memory (AT-VK-08 to 10)" python3 -B tests/wp08_memory.py
step "WP-11, WP-12, WP-14 SPIR-V, next to spirv-val (AT-VK-11 to 13)" python3 -B tests/wp12_spirv.py
step "WP-01, WP-02, WP-15, WP-18 handles, barriers and commands (AT-VK-02, 06, 14, 16)" python3 -B tests/wp15_frames.py
step "WP-09, WP-10, WP-20 uploads and the table of images (AT-VK-10, 18)" python3 -B tests/wp09_upload.py
step "WP-16, WP-17 frames as graphs of passes (AT-VK-14, 15)" python3 -B tests/wp16_graph.py
step "WP-19 pipelines and the file with what is compiled (AT-VK-17)" python3 -B tests/wp19_pipelines.py
step "WP-04, WP-05 the driver on lavapipe, under the validation layer (AT-VK-02, 04 to 06)" python3 -B tests/wp05_driver.py
step "WP-33 windows and images for others, the driver's side (AT-VK-19 to 21)" python3 -B tests/wp33_windows.py
step "WP-22 whose image of a pool is whose (AT-VK-21)" python3 -B tests/wp22_pool.py
step "WP-21 to 26, WP-32 all of it: a scene, uploads, windows, video, and lost drivers (AT-VK-05, 13, 16, 18 to 25)" python3 -B tests/wp23_context.py
step "WP-32 matrices for pictures of video (AT-VK-25)" python3 -B tests/wp32_ycbcr.py
step "WP-30 the program of the README" python3 -B tests/wp30_readme.py
step "WP-06, WP-07, WP-28 the driver from Nitpick's side, and its failures (AT-VK-02, 05, 07, 24)" python3 -B tests/wp06_bridge.py

echo "[ci] $ran of $count steps passed (part $part/$parts)$( (( has_nikos )) || echo ', without the proofs')"
