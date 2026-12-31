#!/usr/bin/env bash
# scripts/build_driver.sh [--fault-inject] [--sanitize] [OUTPUT]
#
# Builds the driver, the program that npkvulkan starts and that talks to Vulkan: C11, without anything of Vulkan or X11
# installed. NITPICK_HOME (../nitpick) has sdk/npkdrv.h. --fault-inject is for tests: a driver that crashes, hangs and
# answers nonsense when it is told to. --sanitize looks for mistakes in the driver itself.
set -euo pipefail
cd "$(dirname "$0")/.."
SDK="${NITPICK_HOME:-../nitpick}/sdk"
[ -f "$SDK/npkdrv.h" ] || { echo "error: no npkdrv.h in $SDK; set NITPICK_HOME" >&2; exit 2; }
python3 -B scripts/wire_header.py --check
flags=(-std=c11 -D_GNU_SOURCE -O2 -g -Wall -Wextra -Werror -Wshadow -Wvla -Wstrict-prototypes -fno-strict-aliasing
       -D_FORTIFY_SOURCE=2 -fstack-protector-strong)
name=npkvk_drv
while [[ "${1:-}" == --* ]]; do
    case "$1" in
    --fault-inject) flags+=(-DNPKVK_FAULT_INJECT); name+=-fault ;;
    --sanitize)
        flags+=(-fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer -U_FORTIFY_SOURCE)
        name+=-sanitize ;;
    *) echo "error: $1?" >&2; exit 2 ;;
    esac
    shift
done
out="${1:-${NPKVULKAN_BUILD_DIR:-$HOME/.cache/npkvulkan/build}/$name}"
mkdir -p "$(dirname "$out")"
# Whoever starts it meanwhile gets a whole one
half="$(mktemp "$out.XXXXXX")"
trap 'rm -f "$half"' EXIT
"${CC:-cc}" "${flags[@]}" -isystem "$SDK" -isystem driver/third_party driver/*.c -o "$half" -ldl
chmod 755 "$half"
mv "$half" "$out"
echo "$out"
