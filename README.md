# npkvulkan

[![CI](https://github.com/shaglama/npkvulkan/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/shaglama/npkvulkan/actions/workflows/ci.yml)

Vulkan for [Nitpick](https://github.com/alternative-intelligence-cp/nitpick), with the vendor's driver in a process of its own. A driver that crashes, hangs or loses its GPU takes nothing with it: the
program gets an error value, starts another one, and draws on. It is the Vulkan layer of the [npkgui](https://github.com/shaglama/npkgui) stack.

![The scene that the tests draw: overlapping rectangles, pictures at four sizes, gradients, and a layer](docs/scene.png)

A program with this library loads no driver, no `libvulkan`, no C library at all. It writes its commands down in memory of its own, checks them, and hands a whole frame over in one call. The other side is a
small C program that looks at every command again before it does the first one.

## What it does

| | |
| :--- | :--- |
| **Frames** | Graphs of passes: barriers are worked out from what each pass says it reads and writes, passes that nobody needs are left out, and images that only live in a frame share memory |
| **Drawing** | Dynamic rendering, push descriptors, one table of up to 4,096 images, two-source blending for text, an sRGB view of every target |
| **Computing** | Compute passes, and helpers that write such shaders: loops, buffers, and sums over any count of numbers |
| **Memory** | Large pieces that are cut up in a few steps, a ring for uploads that grows when a frame needs it, copies by the CPU where the device can do that |
| **Windows** | X11 by a swapchain; Wayland and bare screens by a pool of DMA-BUF images with their age and fences; plain images for pictures of a screen |
| **Video pictures** | `NV12` and `P010` by a sampler of the device, or by a matrix for a shader that is right to the last bit |
| **SPIR-V** | A builder, and a validator by Khronos' grammar that every shader goes through before the driver sees it |
| **Failures** | Deadlines for every call, answers that are only believed when they can be true, and a report with what the driver said last and where the GPU was |

It runs on Vulkan 1.4, and on 1.3 with what [the driver asks for](driver/npkvk_device.c): dynamic rendering, synchronization2, timeline semaphores, descriptor indexing, scalar block layout and push
descriptors. Mesa's drivers and NVIDIA's have all of that. Decoding video comes with [npkvideo](https://github.com/shaglama/npkvideo), whose parsers it needs.

## Use

Build the driver with `scripts/build_driver.sh npkvk_drv`: it needs a C compiler, and nothing of Vulkan. Import the one public file by relative path from a sibling checkout. This draws a frame and reads it back:

```nitpick
mod:hello;
use "../../npkvulkan/src/api/npkvulkan_api.npk".*;

fixed int64:WIDTH = 320i64;
fixed int64:HEIGHT = 200i64;

async func:draw = uint8(string:driver) {
    VkInitDesc:d = raw init_desc(driver);
    VulkanContext:c = relay (await vk_init(@d));                        // starts the driver
    VkSwapchainId:s = relay (await vk_surface_offscreen(@c, WIDTH, HEIGHT));

    FrameTarget:t = relay (await vk_begin_frame(@c, s));
    if (t.outcome == PresentOutcome.Presented) {                        // else there is nothing to draw into just now
        ColorTarget[1]:to = [ColorTarget{ image: t.image, what: RENDER_CLEAR, clear: [1065353216u32, 1056964608u32, 0u32, 1065353216u32] }];     // 1, 0.5, 0, 1
        drop add_graphics_pass(@c.graph, 0i64, 0i64, t.width, t.height, to[0i64...1i64], NO_DEPTH, true);
        // cmd_viewport, cmd_bind_pipeline, graph_push_descriptors and cmd_draw write into c.graph.commands here
        drop end_pass(@c.graph);
        PresentOutcome:o = relay (await vk_submit_and_present(@c, s, to_all[0i64...0i64]));
        if (o != PresentOutcome.Presented) { pass 0u8; }
    }

    buffer:pixels = buffer_new(4i64 * (WIDTH * HEIGHT));
    relay (await vk_readback_frame(@c, s, pixels[0i64...pixels.len]));
    relay (await vk_shutdown(@c));
    pass pixels[2i64];                                                  // the red of the first pixel: blue comes first
};
fixed int64[4]:to_all = [0i64, 0i64, 0i64, 0i64];                       // no rectangles: all has changed

async func:main = int32(cstring[]:argv) {
    if (argv.len < 2i64) { exit 2i32; }
    Result<uint8>:r = await draw(string_from_bytes(argv[1i64].ptr, argv[1i64].len));
    if (r.is_error) { exit 1i32; }
    exit (r.value => int32);
};

func:failsafe = int32(Error:e) {
    pick (e) {
        (EDriverSpawn, EDriverFault, EDriverDeadline, EDriverProtocol, EDriverError, EBridgePoisoned, ERingFull, EShmCreate, EShmSeal, EShmMap) { exit 101i32; },
        (EVkUnsupported, EVkDeviceLost, EVkOutOfMemory, EVkFailed, EVkContextLost, EVkBadUse, EVkBadPipeline) { exit 102i32; },
        (BadPath, DeadlineExceeded, OutOfBounds, IntOverflow, DivByZero, DivOverflow, ShiftRange, LimitViolated, DecreasesViolated) { exit 103i32; },
        (HeapOom, HeapBadRequest, StackExhausted, MachineFault, Unreachable, WildLeak, DriverLeak) { exit 104i32; },
        (*) { exit 105i32; }
    }
    exit 106i32;
};
```

A window of the X server is `vk_surface_x11`, and everything else stays the same. [tests/wp23_context.npk](tests/wp23_context.npk) does all that there is, from pipelines to the end of a driver.

| | |
| :--- | :--- |
| The context | `vk_init`, `init_desc`, `vk_shutdown`, `vk_is_lost`, `vk_next_seed`, `vk_driver_pid`, `vk_counters`, `vk_time_frames`, `vk_gpu_time` |
| Things | `vk_create_buffer`, `vk_create_image`, `vk_create_sampler`, `vk_create_ycbcr_sampler`, `vk_create_layout`, `vk_create_pipeline`, `vk_create_compute_pipeline`, `vk_warm_pipelines`, `vk_flush_pipeline_cache`, `vk_destroy_buffer`, `vk_destroy_image`, `vk_destroy_pipeline` |
| Uploads | `vk_clear_image`, `vk_upload_image_region`, `vk_upload_plane`, `vk_upload_buffer`, `vk_stage` for what shaders read in place, `vk_frame_block` and `vk_frame_buffer` for set 0, `vk_image_place` for the table of images |
| Frames | `vk_begin_frame`, `vk_submit_and_present`, `vk_cancel_frame`, `vk_begin_work`, `vk_submit_work`, `vk_wait_for`, `vk_timeline_reached` |
| Passes | `add_graphics_pass`, `add_compute_pass`, `add_transfer_pass`, `pass_samples`, `pass_uses_buffer`, `pass_copies_from`, `pass_copies_to`, `pass_uses`, `end_pass`, `leave_image`, `transient_image`, `graph_push_descriptors`, `graph_copy_image` |
| Commands | `cmd_viewport`, `cmd_bind_pipeline`, `cmd_push_constants`, `cmd_bind_frame`, `cmd_bind_vertices`, `cmd_bind_index`, `cmd_draw`, `cmd_draw_indexed_instanced`, `cmd_dispatch`, `cmd_copy_buffer`, `cmd_copy_to_image`, `cmd_copy_from_image`, `cmd_clear_image` |
| Surfaces | `vk_surface_x11`, `vk_surface_dmabuf`, `vk_surface_offscreen`, `vk_surface_resize`, `vk_surface_destroy`, `vk_surface_nature`, `vk_pool_image`, `vk_pool_submitted`, `vk_pool_released` |
| Back again | `vk_readback_frame`, `vk_readback_image`, `vk_read_buffer` |
| Shaders | `spirv_builder`, `validate_spirv_module`, `begin_kernel`, `prefix_sum_module`, `ycbcr_rows` |

What to know before relying on it:

- **A frame that isn't there is no error.** `vk_begin_frame` and `vk_submit_and_present` say `TimedOut`, `Skipped`, `NoFreeImage`, `OutOfDate`, `Suboptimal` or `SurfaceLost`; except for the last one, the next
  frame may be there again. Errors mean that the call can't be repeated.
- **After a loss** (`vk_is_lost`) every call fails with `EVkContextLost`. Call `vk_shutdown`, and `vk_init` again with `gen_seed` from `vk_next_seed`: handles of the old context then mean nothing to the new one.
  Everything has to be made again; what the device had compiled comes from the file in `cache_dir`.
- **Pipelines are made between frames**, never in one: each can take long. `vk_warm_pipelines` makes a few of a list at a time.
- **Shaders find things in fixed places**: set 0 has the numbers of a frame (binding 0) and three tables, set 1 the table of images (binding 0) and four samplers (binding 1), set 2 what is pushed. Records are laid
  out by the scalar rules, and `main` is where they begin. [npkshader](https://github.com/shaglama/npkshader) compiles such shaders.
- **An image with smaller levels** gets each of them with `vk_upload_image_region`. `pass_samples` and `leave_image` mean all of them, and `pass_uses` takes the number of one or `EVERY_LEVEL`.
- **Numbers of floating point are given by their bits**: the library itself has none.
- **An image of a pool** that others show goes through `vk_begin_frame`, `vk_submit_and_present`, your `wl_surface.commit` or page flip, `vk_pool_submitted`, and, when the other side is done, `vk_pool_released`.
  `vk_pool_image` gives its file and layout, from which its buffer is made once.
- **A driver that crashes leaves no core dump**: writing one takes a second or more, and only then would the program hear of it. `NPKVK_CORE=1` in `VkInitDesc.env` allows them.
- **Destroy a surface before its window**: when `vk_surface_destroy` has returned, the driver has let go of it.
- **One task uses a context.** The bridge to the driver takes one call at a time.

## What it costs

Calls to another process are not free, but a frame needs only two of them. On one core of a Xeon Gold 6146 from 2017, in microseconds, the median of 10,000:

| | |
| :--- | ---: |
| A call that does nothing | 25 |
| What a frame of the scene above takes longer than its driver needs, uploads and all | 80 to 210 |
| For comparison: a frame at 60 Hz | 16,667 |

## How it is tested

Everything runs on Mesa's `lavapipe`, a Vulkan device on the CPU, and under Khronos' validation layer with its checks of synchronisation, which has to be silent. No physical GPU has been used yet.

| | |
| :--- | :--- |
| The scene | Within 1 of 255 of what its description gives by formula, the same bytes at `-O0` and `-O2` and with Vulkan 1.3 |
| Uploads | 3,200 rectangles in any order, by both ways, and images that are cleared in between, are what a model in plain memory says |
| Barriers | 90,000 uses of buffers and images, and 28,000 passes of random graphs, played through by Vulkan's rules for each stage alone: never one too few, and never one more for a single thing |
| Windows | What the X server has in a window is what was drawn, through sizes that change; a window that goes first costs only its surface |
| Images for others | Another mapping of the same file has the same pixels |
| The driver alone | Built with the address and undefined behaviour sanitizers: 110 calls with one wrong command do nothing at all, and 1,200 frames that are changed at random end nothing |
| Lost drivers | Crashes, hangs, a spoiled ring, a lost device and 15 answers that can't be true are found out, leave no file and no memory behind, and the next context draws the same picture |
| SPIR-V | 7,200 modules that are changed at random: none is taken that Khronos' `spirv-val` refuses for its structure |
| Proofs | NIKOS, on 10 harnesses that give any numbers to whatever reads from the driver, to memory, places and matrices: no fault of memory and no undefined operation. Nitpick's own traps are not a part of that |

The numbers of all of this are in the [milestones](roadmap/MILESTONES.md).

```sh
python3 tests/suite.py --references     # numpy, and the validation layer where it isn't installed
scripts/ci.sh                           # every gate
```

It needs Linux on x86-64, LLVM 20.1.8, a C compiler, Python 3.14, `npkc`, `spirv-tools`, `mesa-vulkan-drivers`, `Xvfb`, and Nitpick itself checked out next to this repository. The proofs need NIKOS; without it
`NPKVULKAN_ALLOW_NO_NIKOS=1` leaves them out.

| | |
| :--- | :--- |
| `src/api` | The file to import, and the context |
| `src/bridge`, `driver` | The driver's process: starting and watching it, and the process itself |
| `src/contracts` | Handles, Vulkan's numbers, and what goes over the wire |
| `src/sync_graph`, `src/encode` | Graphs and barriers; commands, pipelines, the table of images, colours of video |
| `src/memory`, `src/wsi`, `src/spirv` | Places in GPU memory and uploads; windows and images for others; the builder and the validator |
| [Blueprint](research/NPKVULKAN-MASTER-BLUEPRINT.md) | The design, the interfaces that others rely on, the work packages and their acceptance tests |

## License

Apache-2.0. See [LICENSE](LICENSE). `driver/third_party` has Khronos' headers, unchanged, Apache-2.0 or MIT.
