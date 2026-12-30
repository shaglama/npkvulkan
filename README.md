# npkvulkan

A Vulkan binding for the [npkgui](https://github.com/shaglama/npkgui) stack, in [Nitpick](https://github.com/alternative-intelligence-cp/nitpick), without C libraries. It will drive Vulkan 1.4, or 1.3, from a process of its own. The application never loads a driver, so a driver that crashes takes no window with it.

**Planned.** Nothing here can be used yet. The [execution order](https://github.com/shaglama/npkgui/blob/main/roadmap/EXECUTION-ORDER.md) shows what comes before it.

## What it will do

- A supervised driver process, which gets batches of commands over shared memory. When it dies, the application gets an error value and can start another one.
- Typed handles, and checks of sizes, ranges and lifetimes before anything reaches the driver.
- Graphics, transfer, compute, and the Vulkan Video commands that a video player needs.
- A headless mode for tests, with lavapipe.

[npkrender-gpu](https://github.com/shaglama/npkrender-gpu) draws user interfaces through it, and [npkvideo](https://github.com/shaglama/npkvideo) decodes with it. [npkshader](https://github.com/shaglama/npkshader) makes its shaders.

## What's here

| | |
|---|---|
| [Blueprint](research/NPKVULKAN-MASTER-BLUEPRINT.md) | The design, the interfaces that others rely on, the work packages and their acceptance tests |
| [Phase 0](roadmap/PHASE0-CHECKLIST.md) | Where to begin |
| `src/seed` | Small programs that pin down the riskiest arithmetic of the plan |

`scripts/verify_seed.sh` builds the seed with `npkc`, runs it at `-O0` and `-O2`, and has NIKOS check it where that is installed. It
needs Linux on x86-64 and LLVM 20.1.8.

## License

Apache-2.0. See [LICENSE](LICENSE).
