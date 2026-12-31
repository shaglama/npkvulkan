#!/usr/bin/env bash
# .github/ci/setup-tools.sh TOOLS_DIR
#
# Gets every tool scripts/ci.sh needs onto a GitHub-hosted Ubuntu 26.04 runner, from the pins in
# .github/ci/pins.env, and writes TOOLS_DIR/env.sh for the next step to source. Everything
# downloaded is checked against its sha256 before use, on a cache hit too.
#
# NPKVULKAN_CI_SKIP_APT=1 still fetches and checks the LLVM packages, but skips installing them,
# and uses the llc/opt/ld.lld already on PATH (for a local trial run without root); their version
# is still asserted.
set -euo pipefail

T="$(mkdir -p "$1" && cd "$1" && pwd)"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=pins.env
source "$HERE/pins.env"

say() { echo "[setup] $*"; }
die() { echo "[setup] error: $*" >&2; exit 1; }
check_sha() { # file sha256
    local got
    got="$(sha256sum "$1" | cut -d' ' -f1)"
    [[ "$got" == "$2" ]] || die "$1: sha256 $got, expected $2"
}
fetch() { # url file sha256: download unless a good copy is already there
    if [[ -f "$2" ]] && [[ "$(sha256sum "$2" | cut -d' ' -f1)" == "$3" ]]; then return 0; fi
    curl -fsSL --retry 3 -o "$2.part" "$1"
    check_sha "$2.part" "$3"
    mv "$2.part" "$2"
}

# 1. LLVM 20.1.8 (llc, opt, ld.lld)
mkdir -p "$T/debs"
debs=()
while read -r spec; do
    [[ -n "$spec" ]] || continue
    pkg="${spec%%:*}"; sha="${spec#*:}"
    f="$T/debs/${pkg}_${LLVM_DEB_VER}_amd64.deb"
    fetch "$LLVM_POOL/${pkg}_${LLVM_DEB_VER}_amd64.deb" "$f" "$sha"
    debs+=("$f")
done <<< "$LLVM_DEBS"
say "${#debs[@]} LLVM packages fetched and checked"
if [[ "${NPKVULKAN_CI_SKIP_APT:-0}" != "1" ]]; then
    say "installing ${#debs[@]} LLVM packages"
    sudo apt-get update -qq
    sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends --reinstall --allow-downgrades "${debs[@]}" >/dev/null
    say "installing SPIR-V's tools, Mesa's lavapipe, the validation layer and an X server without a screen"
    sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends spirv-tools mesa-vulkan-drivers vulkan-validationlayers libvulkan1 libxcb1 xvfb gcc libc6-dev >/dev/null
    LLVM_BIN=/usr/lib/llvm-20/bin
else
    LLVM_BIN="${LLVM_BIN:-/usr/lib/llvm-20/bin}"
    [[ -x "$LLVM_BIN/llc" ]] || LLVM_BIN="$(dirname "$(readlink -f "$(command -v llc)")")"
fi
for t in llc opt ld.lld; do
    [[ -x "$LLVM_BIN/$t" ]] || die "$LLVM_BIN/$t is missing"
    "$LLVM_BIN/$t" --version | grep -q "$LLVM_VERSION" || die "$LLVM_BIN/$t is not LLVM $LLVM_VERSION"
done
say "LLVM $LLVM_VERSION: $LLVM_BIN"
export PATH="$LLVM_BIN:$PATH"
LLC="$LLVM_BIN/llc"; LLD="$LLVM_BIN/ld.lld"

# 2. The Nitpick compiler at NITPICK_COMMIT (INSTALL.md section 3), cached as $T/npk/build/{npkc,npkrt.o,npkc.ll}
#    with its lib/
B="$T/npk/build"
if [[ -f "$B/npkc.ll" && -x "$B/npkc" && -f "$B/npkrt.o" && -d "$T/npk/lib" ]] \
   && [[ "$(sha256sum "$B/npkc.ll" | cut -d' ' -f1)" == "$NITPICK_IR_SHA256" ]]; then
    say "compiler from cache"
else
    rm -rf "$T/npk-src" "$T/npk"
    git init -q "$T/npk-src"
    git -C "$T/npk-src" fetch -q --depth 1 "$NITPICK_REPO" "$NITPICK_COMMIT"
    git -C "$T/npk-src" checkout -q FETCH_HEAD
    [[ "$(git -C "$T/npk-src" rev-parse HEAD)" == "$NITPICK_COMMIT" ]] || die "compiler checkout is not $NITPICK_COMMIT"
    mkdir -p "$B"
    (
        cd "$T/npk-src"
        asm="$LLC -O0 -filetype=obj -relocation-model=static"
        $asm runtime/npkrt.ll -o "$B/npkrt.o"
        $asm bootstrap/seed/stage1.ll -o "$B/builder.o"
        "$LLD" -static -o "$B/builder" "$B/builder.o" "$B/npkrt.o"
        ulimit -n 1024
        "$B/builder" src/npkc.npk -o "$B/npkc.ll"
        check_sha "$B/npkc.ll" "$NITPICK_IR_SHA256"
        $asm "$B/npkc.ll" -o "$B/npkc.o"
        "$LLD" -static -o "$B/npkc" "$B/npkc.o" "$B/npkrt.o"
    )
    cp -R "$T/npk-src/lib" "$T/npk/lib"
    rm -rf "$T/npk-src" "$B/builder" "$B/builder.o" "$B/npkc.o"
    say "compiler built at $NITPICK_COMMIT"
fi
check_sha "$B/npkc.ll" "$NITPICK_IR_SHA256"
check_sha "$B/npkc" "$NPKC_SHA256"
check_sha "$B/npkrt.o" "$NPKRT_O_SHA256"
say "npkc.ll, npkc and npkrt.o match their pinned sha256"

# 3. Standalone CPython 3.14.11 with the reference modules, from hashed wheels
PY_TAR="$T/cpython-3.14.11.tar.gz"
fetch "$CPYTHON_URL" "$PY_TAR" "$CPYTHON_SHA256"
if [[ ! -x "$T/python/bin/python3.14" || ! -f "$T/python/.sha256" || "$(cat "$T/python/.sha256")" != "$CPYTHON_SHA256" ]]; then
    rm -rf "$T/python" "$T/venv"
    tar -xzf "$PY_TAR" -C "$T"
    echo "$CPYTHON_SHA256" > "$T/python/.sha256"
fi
REQ_SHA="$(sha256sum "$HERE/requirements.txt" | cut -d' ' -f1)"
if [[ ! -x "$T/venv/bin/python" || ! -f "$T/venv/.req-sha" || "$(cat "$T/venv/.req-sha")" != "$REQ_SHA" ]]; then
    rm -rf "$T/venv"
    "$T/python/bin/python3.14" -m venv "$T/venv"
    "$T/venv/bin/pip" install -q --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -r "$HERE/requirements.txt"
    echo "$REQ_SHA" > "$T/venv/.req-sha"
fi
say "$("$T/venv/bin/python" -I -c 'import numpy, sys; print("Python", sys.version.split()[0], "with numpy", numpy.__version__)')"

cat > "$T/env.sh" <<EOF
export PATH="$T/venv/bin:$B:$LLVM_BIN:\$PATH"
export LLVM_BIN="$LLVM_BIN"
export NPKC="$B/npkc"
export NPKRT="$B/npkrt.o"
export NPKVULKAN_ALLOW_NO_NIKOS=1
EOF
say "tools ready; source $T/env.sh"
