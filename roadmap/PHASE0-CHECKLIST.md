Model: Neon
Date: 2026-12-27

# `shaglama/npkvulkan` Phase-0 Bootstrap Checklist

- **Upstream Repository**: `https://github.com/shaglama/npkvulkan` (skeleton commit `8c9b51593f14b2ca63fe440019fe382d2bb04d33`)
- **Ecosystem Build Tier**: `Tier 1` (Linux-only)
- **Scope**: `30` Work Packages | `12` Frozen Interface Ports | `24` Acceptance Gates

## Included Blueprints
- `research/NPKVULKAN-MASTER-BLUEPRINT.md`

## Phase-0 Seeds

Each seed compiles with `npkc --extra-picky=no-wildx`, links and exits `0` at `-O0` and `-O2`. A NIKOS pass covers the calls the seed's harness makes with its fixed arguments; it does not cover every input or Nitpick's own traps (`IntOverflow`, `ShiftRange`, ...). See the header of `scripts/verify_seed.sh`.

- `src/seed/npkvulkan_seed.npk`: NIKOS `0` errors, `0` warnings (`63` checks: `34` `Ok`, `29` `Unreachable`)

## Quick Verification Command
```bash
./scripts/verify_seed.sh                  # skips NIKOS, out loud, when it is not installed
./scripts/verify_seed.sh --require-nikos  # CI and before landing
```
