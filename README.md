# npkvulkan

A Vulkan binding for the [npkgui](https://github.com/shaglama/npkgui) stack, in [Nitpick](https://github.com/alternative-intelligence-cp/nitpick), without C libraries. It will drive Vulkan 1.4, or 1.3, from a process of its own. The application never loads a driver, so a driver that crashes takes no window with it.

**In work.** It draws: frames as graphs of passes, in windows of the X server, in images that a Wayland compositor or the kernel shows, or in memory. When the driver crashes, hangs or answers nonsense the program gets an error value, and a new context draws the same picture. Video and YCbCr pictures are next. The [execution order](https://github.com/shaglama/npkgui/blob/main/roadmap/EXECUTION-ORDER.md) shows what is done.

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
| `driver` | The driver's process, in C, with Khronos' headers. `scripts/build_driver.sh` builds it; nothing of Vulkan has to be installed for that |
| `src/api` | The context: what a renderer calls |
| `src/wsi` | Windows, and images that others show |
| `src/bridge` | Starts it, speaks with it, and finds out when something is wrong with it |
| `src/contracts` | Handles, Vulkan's numbers, and what goes over the wire |
| `src/memory` | Places in large pieces of GPU memory, and the ring that uploads go through |
| `src/spirv` | A builder of SPIR-V, and a validator by Khronos' grammar for modules from anywhere |
| `src/sync_graph` | A frame as a graph of passes: the barriers between them, and memory for images that live only in it |
| `src/encode` | Its commands, the table of images, and pipelines with the file that keeps what was compiled |

`scripts/ci.sh` runs every test. It needs Linux on x86-64, `npkc`, LLVM 20.1.8, a C compiler, Python 3.14, `spirv-tools`, Mesa's lavapipe, Xvfb, Khronos' validation layer (`python3 tests/suite.py --references` gets it where it isn't installed) and NIKOS, and [Nitpick](https://github.com/alternative-intelligence-cp/nitpick) checked out
next to this repository.

## License

Apache-2.0. See [LICENSE](LICENSE).
