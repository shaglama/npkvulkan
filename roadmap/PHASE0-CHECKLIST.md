Model: Neon
Date: 2026-12-27

# `shaglama/npkvulkan` Phase-0 Bootstrap Checklist

- **Upstream Repository**: `https://github.com/shaglama/npkvulkan` (skeleton commit `8c9b51593f14b2ca63fe440019fe382d2bb04d33`)
- **Ecosystem Build Tier**: `Tier 1` (Linux-only)
- **Scope**: `31` Work Packages | `11` Frozen Interface Ports | `26` Acceptance Gates (`WP-VK-13`, `WP-VK-27` and `PORT-VK-06` moved to `npkrender-gpu`; their ids are not reused)

## Included Blueprints
- `research/NPKVULKAN-MASTER-BLUEPRINT.md`

## Phase-0 Seeds

Each seed compiles with `npkc --extra-picky=no-wildx`, links and exits `0` at `-O0` and `-O2`. A NIKOS pass covers the calls the seed's harness makes with its fixed arguments; it does not cover every input or Nitpick's own traps (`IntOverflow`, `ShiftRange`, ...). See the header of `scripts/verify_seed.sh`.

- `src/seed/npkvulkan_seed.npk`: NIKOS `0` errors, `0` warnings (`63` checks: `34` `Ok`, `29` `Unreachable`)

## Open Requests to Nitpick

The plan works without these; each one removes a workaround named in the blueprint.

- `nbridge::spawn_driver` passes an empty `envp` and takes no environment argument. The driver applies an allowlisted `env_block` with `setenv` after it starts, which cannot affect the dynamic loader (`LD_LIBRARY_PATH`). Requested: an optional `envp` argument (blueprint §4.1 item 2).
- `nbridge::recv_fd` receives with flags `0`, so a received descriptor is not close-on-exec until the host sets it. Requested: `MSG_CMSG_CLOEXEC` (blueprint §4.1 item 2).
- `sdk/npkdrv.h` has no helper for sending a descriptor to the host. `driver/npkvk_wsi.c` writes its own `sendmsg` (`WP-VK-33`).
- There is no count-leading-zeros or count-trailing-zeros builtin. `tlsf_allocator.npk` carries its own (`WP-VK-08`).

## Quick Verification Command
```bash
./scripts/verify_seed.sh                  # skips NIKOS, out loud, when it is not installed
./scripts/verify_seed.sh --require-nikos  # CI and before landing
```
