Model: Neon
Date: 2026-12-27
Project: `npkvulkan` (Vulkan 1.4 & 1.3 Graphics/Compute Library & `D-149` Supervised GPU Bridge for Nitpick)
Target Repository: `https://github.com/shaglama/npkvulkan` (initial commit `8c9b51593f14b2ca63fe440019fe382d2bb04d33`, `Apache-2.0`)
Companion Repositories: `npkrender-fb` (`c6fadab`), `npkrender-gui` (`c3dab1e`), `npkgui` (`80aed38`), `npkcompress` (`e934f11`), `npkimg` (`91ed846`)
Mandate: `safety > correctness > performance > all else` (`100% --extra-picky=no-wildx`, strict `D-149` / `D-055` out-of-process `NPKDRV03` driver supervision, zero C++ `glslang`/`shaderc`, pure-Nitpick SPIR-V 1.6 emitter/validator, integer TLSF sub-allocator, Z3/`npkprove` + NIKOS `SAFE`)

# `npkvulkan` Master Architecture & Parallel Implementation Blueprint

## 1. Executive Mandate & Why `npkvulkan` Exists

**`shaglama/npkvulkan`** (`NPKVulkan -- Vulkan Library in Nitpick`, initial commit `8c9b51593f14b2ca63fe440019fe382d2bb04d33`, `Apache-2.0`) is Nitpick's foundational GPU graphics and compute library. It powers **`npkrender-gui`** (as the primary hardware-accelerated 2D/UI backend for **`npkgui`** and **`nitpick-ide` / Anvil**) while exposing a clean, general-purpose, type-safe Vulkan 1.4 (with Vulkan 1.3 fallback) graphics, transfer, and compute API for future 3D, and scientific compute workloads, and the Vulkan Video decode and YCbCr sampler commands `npkvideo` is built on (`WP-VK-31`, `WP-VK-32`).

Unlike Rust (`ash`, `vulkano`, `wgpu-hal`), Zig, or Go Vulkan bindings that link `libvulkan.so.1` and vendor Installable Client Drivers (`libvulkan_radeon.so`, `libvulkan_intel.so`, `libGLX_nvidia.so.0`, `libMali.so`) **directly into the application's address space**, Nitpick enforces **Decision `D-149` over `D-055`** (`nitpick/meta/specs/MODULE_REFERENCE.md` §5 and `lib/nbridge.npk`):

1. **Zero In-Process C FFI (`D-149` Invariant)**: In Nitpick, foreign C/C++ vendor blobs **never** share an address space with the verified Nitpick Trusted Computing Base (TCB). Past an in-process FFI call, a GPU driver segfault, heap scribble, unbounded shader compiler `alloca`, or kernel-driver deadlock destroys the process before Nitpick's `failsafe` handler can execute.
2. **Faults Arrive as Values (`NPKDRV03` Wire Bridge)**: `npkvulkan` splits cleanly into:
   - **95% Pure Verified Nitpick (`src/*.npk`, `--extra-picky=no-wildx`)**: Owns generation-counted handle registries, pure-Nitpick **SPIR-V 1.6** bytecode construction and §2.4 structural validation (zero C++ `glslang`/`shaderc`!), `O(1)` integer **Two-Level Segregated Fit (TLSF)** memory sub-allocation, **Render-Graph `Synchronization2`** automatic hazard and image-layout barrier synthesis, push-descriptor / descriptor-buffer state validation, and high-throughput command-stream batching, copied once per submit into a sealed `memfd_create` shared-memory arena (`Shm`).
   - **5% Disposable Supervised Companion Driver (`driver/npkvk_drv.c`, `< 1,400` LOC, and `driver/npkvk_video.c`, `< 900` LOC, C11 over `sdk/npkdrv.h`)**: Spawned and supervised via `nbridge::spawn_driver` (`CLONE_PIDFD`, `NPKDRV03` magic `0x4E504B4452563033`, `D-179` FNV-1a interface hash `0xCBF5DAE484222325`), dynamically loading `libvulkan.so.1` via `dlopen`/`vkGetInstanceProcAddr` in an unprivileged child process. If the vendor Vulkan ICD segfaults, leaks, violates wire bounds, or hangs in `vkAcquireNextImageKHR` / `vkQueueSubmit2` past `Duration:within`, `nbridge` kills the child via `pidfd` and returns a typed Nitpick error (`EDriverFault`, `EDriverDeadline`, `EDriverProtocol`, `EDriverError`) so `npkrender-gui` fails over seamlessly in `< 1` frame to **`npkrender-fb`**!
3. **Sub-2% IPC Overhead via Batched Command Streams & Zero-Copy `DMA-BUF` Staging**: Drawing directly on Mesa Virtio-GPU **Venus** ([Mesa Venus Docs](https://docs.mesa3d.org/drivers/venus.html)) and on the per-dispatch IPC cost measured for browser WebGPU ([arXiv:2610.39761](https://arxiv.org/html/2610.39761v1)), `npkvulkan` never performs a synchronous IPC round-trip per draw or bind call. Recording encodes packed 8-byte-aligned opcodes into an ordinary Nitpick buffer (`0` syscalls during command recording); the generated `D-179` stub copies that batch into the sealed `Shm` region **once per frame**, when it is submitted, while vertex buffers, Slug 2026 curve/band texel buffers, and glyph/image staging arenas map zero-copy `VK_EXT_external_memory_dma_buf` pages exported via `SCM_RIGHTS` (or fall back to the already-mapped `NPKDRV03` `Shm` bulk region).

---

## 2. Vulkan 1.4 Core Baseline & 2025–2026 Threat Model

### 2.1 Modern Vulkan 1.4 First (with Graceful Vulkan 1.3 Fallback)

Khronos ratified **Vulkan 1.4** on December 3, 2024 ([Khronos Vulkan-Guide](https://github.com/KhronosGroup/Vulkan-Guide/blob/main/chapters/versions.adoc)), and Mesa 25.0+ (February 2025) advertises Vulkan 1.4 on RADV (AMD GFX8+), ANV (Intel), NVK (NVIDIA Turing+), Turnip (Adreno a7xx), and **Lavapipe** (`llvmpipe` CPU software Vulkan 1.4 ICD for deterministic CI) ([Mesa 25.0.0 Release Notes](https://docs.mesa3d.org/relnotes/25.0.0.html)). `npkvulkan` targets **Vulkan 1.4 as primary** and **Vulkan 1.3 as minimum baseline**, eliminating legacy Vulkan 1.0–1.2 ceremony:

| Capability | Vulkan Status | Legacy Objects Eliminated | Exact `npkvulkan` Engineering Contract |
| :--- | :--- | :--- | :--- |
| **Dynamic Rendering** (`VK_KHR_dynamic_rendering` + `local_read`) | Core in **1.3** (`local_read` core in **1.4**) | `VkRenderPass`, `VkFramebuffer`, subpass boilerplate | **100% Dynamic Rendering**: every pass begins with `CmdBeginRendering` (`VkRenderingInfo` + `VkRenderingAttachmentInfo`) and pipelines bind `VkPipelineRenderingCreateInfo` ([VK_VERSION_1_4](https://docs.vulkan.org/refpages/latest/refpages/source/VK_VERSION_1_4.html)). |
| **`Synchronization2`** (`VK_KHR_synchronization2`) | Core in **1.3** | Legacy 32-bit stage masks, `vkQueueSubmit` v1 | Exclusive use of 64-bit `VkPipelineStageFlags2`, `VkAccessFlags2`, `vkCmdPipelineBarrier2`, `vkQueueSubmit2`, and `VK_IMAGE_LAYOUT_ATTACHMENT_OPTIMAL` / `READ_ONLY_OPTIMAL`. |
| **Timeline Semaphores** (`VK_KHR_timeline_semaphore`) | Core in **1.2** | `VkFence` pools, per-frame fence resets | Monotonic `uint64` frame timeline value per queue; host checks completion via `vkGetSemaphoreCounterValue` / bounded `vkWaitSemaphores` (binary semaphores used strictly at WSI `Acquire`/`Present` edges). |
| **Inline Shader Modules** (`VK_KHR_maintenance5` & `maintenance6`) | Core in **1.4** (ext on 1.3) | `VkShaderModule` create/destroy lifecycle | On 1.4 (or 1.3 + `maintenance5`), chain `VkShaderModuleCreateInfo` directly into `VkPipelineShaderStageCreateInfo.pNext`; on bare 1.3, driver shim creates/destroys temporary `VkShaderModule` inside `create_graphics_pipeline`. |
| **Push Descriptors & 256-B Push Constants** (`VK_KHR_push_descriptor`) | Core in **1.4** (gated by `Vulkan14Features::pushDescriptor`) | `VkDescriptorPool` fragmentation for dynamic draws | Use 256-byte push constants (`128` B fallback on 1.3) for per-batch transforms/clip rects + Push Descriptors (or `VK_EXT_descriptor_indexing` bindless sampled-image array for `npkrender-gui` image/glyph atlases). |
| **Host Image Copy** (`VK_EXT_host_image_copy`) | Core in **1.4** (mandatory when no dedicated transfer queue exists) | Staging-buffer allocation + GPU copy cmd for small glyph/icon updates | When `hostImageCopy == VK_TRUE`, `npkvk-driver` uploads dirty glyph-atlas shelves directly from `Shm` via `vkCopyMemoryToImage` + `vkTransitionImageLayout`; otherwise routes through the persistent `Shm`/TLSF staging ring. |
| **Scalar Block Layout & Pipeline Robustness** | Required in **1.4** (`scalarBlockLayout`, `VK_EXT_pipeline_robustness`) | `std140` / `std430` vec3 padding bugs & OOB shader reads | All Nitpick<->SPIR-V structs use explicit natural scalar offsets (`scalarBlockLayout`) and pipelines enable `VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_ROBUST_BUFFER_ACCESS_2` where supported. |

#### Guaranteed Vulkan 1.3 vs Vulkan 1.4 Limit Thresholds Enforced by `npkvulkan`

| Limit Constant | Vulkan 1.3 Floor | Vulkan 1.4 Floor | `npkvulkan` Static Validation Rule |
| :--- | :---: | :---: | :--- |
| `maxPushConstantsSize` | `128` B | `256` B | `DeviceCaps.max_push_const_bytes`; SPIR-V validator rejects `PushConstant` blocks exceeding negotiated cap. |
| `bufferImageGranularity` | `<= 131,072` B | `<= 4,096` B | TLSF allocator segregates linear buffers from optimal images or aligns cross-type neighbours to `DeviceCaps.buf_img_granularity`. |
| `maxImageDimension2D` | `4,096` px | `8,192` px | Default `npkrender-gui` glyph/image atlas page size is `2048 x 2048` (safe on 100% of 1.3 & 1.4 devices), scaling to `4096 x 4096` when advertised. |
| `maxBoundDescriptorSets` | `4` | `7` | Core engine uses `<= 4` sets (`Set 0`: Global Frame/LUTs, `Set 1`: Bindless/Atlas Textures, `Set 2`: Scene/Slug Storage Buffers, `Set 3`: Custom Pass). |
| `maxComputeWorkGroupInvocations` | `128` | `256` | Compute shaders validate `local_x * local_y * local_z <= DeviceCaps.max_wg_invocations`. |

### 2.2 Real 2025–2026 GPU & Vulkan CVEs and How `npkvulkan` Avoids or Contains Them

| CVE / Incident | Affected Component & Root Cause | Real-World Impact | How `npkvulkan` Avoids or Contains It |
| :--- | :--- | :--- | :--- |
| **`CVE-2026-5281`** | Chromium **Dawn** WebGPU/Vulkan backend — Use-After-Free (`CWE-416`), **CISA KEV actively exploited zero-day (Apr 2026, CVSS 8.8)** ([NVD](https://nvd.nist.gov/vuln/detail/cve-2026-5281)). | Arbitrary code execution inside in-process/privileged GPU host. | Nitpick resources use `(slot: int32, gen: uint32)` generation-counted handles (`PORT-VK-01`) with epoch-deferred retirement (`slot_retire_epoch < completed_timeline_val`), and the C driver runs out-of-process (`D-149`). |
| **`CVE-2026-40393`** | **Mesa NIR** shader compiler (`< 25.3.6` / `< 26.0.1`) — Unbounded stack `alloca` driven by shader struct field count -> OOB stack write ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-40393)). | Untrusted/malformed SPIR-V corrupts driver thread stack. | `npkvulkan`'s pure-Nitpick SPIR-V validator (`PORT-VK-05`) enforces hard caps (`max_struct_members <= 128`, `max_id_bound <= 4,194,303`, `max_cfg_depth <= 64`) *before* any word crosses `NPKDRV03` into `libvulkan.so.1`! |
| **`CVE-2026-97620`** | Linux kernel `drm/xe` on Intel Xe2+ (Lunar Lake, Battlemage) — the untyped L1 dataport cache is not flushed before memory is released for reuse; fixed in 6.12.112 and 6.18.53 ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-97620)). | Late L1 write-back leaks or corrupts another workload's memory. | Only the kernel update closes it: no user-space barrier or process split can. `npkvulkan` keeps its slabs alive for the life of the context, so it rarely releases memory, and it never treats fresh `VkDeviceMemory` as zeroed or trusted. |
| **`CVE-2026-19096` & `CVE-2026-5729`** | **Arm Mali** Valhall / 5th Gen **kernel** drivers (`r40p0–r56p0` and `r50p0–r54p3`, `r55p0`) — Use-After-Free through GPU memory operations; fixed in `r56p1` and `r56p0` ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-19096)). | A local user process gains access to freed kernel-managed memory. | TLSF sub-allocator (`PORT-VK-04`) pools large stable `16–64 MiB` `VkDeviceMemory` slabs instead of calling `vkAllocateMemory`/`vkFreeMemory` per frame, so ordinary use stays off the affected path. A kernel bug is not contained by `D-149`: the driver update is the fix. |
| **`CVE-2026-24187` & `CVE-2026-24192`** | **NVIDIA** Linux Display Driver (`< 595.71.05`) — UAF and integer-conversion heap buffer overflow ([ALAS2023NVIDIA-2026-285](https://alas.aws.amazon.com/AL2023/ALAS2023NVIDIA-2026-285.html)). | Driver segfault / heap corruption taking down linked GUI apps. | `npkvk-driver` crashes outside the Nitpick TCB; `nbridge` reaps `pidfd`, surfaces `EDriverFault`, and `npkrender-gui` switches live to `npkrender-fb` without losing a single byte of application state! |
| **NVIDIA R610 `swapchain_maintenance1` & Unbounded `Acquire` Waits (2026)** | NVIDIA `610.57.04` fails to signal 2nd+ present fences after multiple `OUT_OF_DATE` ([NVIDIA Forum Sep 2026](https://forums.developer.nvidia.com/t/vk-khr-swapchain-maintainance1-present-fences-dont-get-signaled-after-multiple-out-of-date/382630)); a `vkAcquireNextImageKHR` with `timeout = UINT64_MAX` may block forever while the compositor holds every image. | Permanent UI freeze on window resize or minimize. | `npkvulkan` **forbids `UINT64_MAX` waits**: every `NPKDRV03` `extern` call carries a bounded `Duration:within` (`<= 50 ms` interactive, `<= 500 ms` pipeline compile), and every `Acquire` and `WaitSemaphores` inside the driver uses a shorter Vulkan timeout than that, so an ordinary `VK_TIMEOUT` returns as a value before `nbridge` kills the child, and skips swapchain acquire when surface extent is `0 x 0` or Wayland surface is occluded! |

---

## 3. Repository Layout & Architecture (`shaglama/npkvulkan`)

Aligning directly with the existing `research/`, `roadmap/`, and `src/` directories in `shaglama/npkvulkan` (`8c9b515`):

```
npkvulkan/
├── LICENSE                                  # Existing Apache-2.0 (commit 8c9b515)
├── README.md                                # Architecture, D-149 supervision model & Lavapipe CI guide
├── nitpick.toml                             # Package manifest (--extra-picky=no-wildx, nbridge stdlib)
├── research/
│   └── NPKVULKAN-MASTER-BLUEPRINT.md        # This master blueprint
├── roadmap/
│   └── MILESTONES.md                        # Track A..F parallel execution checklist & gate log
├── scripts/
│   ├── build_driver.sh                      # Builds C11 driver/npkvk_drv.c against Nitpick sdk/npkdrv.h (-Wall -Wextra -Werror -fPIE -Wl,-z,relro,-z,now)
│   ├── build_npk.sh                         # Compiles src/*.npk with npkc --extra-picky=no-wildx
│   ├── verify_seed.sh                       # Runs Phase-0 seed -O0/-O2 ELF parity + SROA -> ikos-pp -> ikos-analyzer SAFE gate
│   └── run_lavapipe_ci.sh                   # Headless Mesa Lavapipe Vulkan 1.4 golden-triangle, compute & fault-injection suite
├── driver/                                  # Outside Nitpick TCB (D-149 disposable supervised process, C11)
│   ├── vk_dispatch_min.h                    # Minimal zero-dependency Vulkan 1.3/1.4 function-pointer table (loaded via dlopen("libvulkan.so.1"))
│   ├── npkvk_wire_abi.h                     # Shared packed command-stream opcodes & result codes matching src/contracts/wire_opcodes.npk
│   ├── npkvk_video_abi.h                    # WP-VK-31: C side of video_opcodes.npk
│   ├── npkvk_video.c                        # WP-VK-31: VK_KHR_video_decode_queue sessions, parameters & decode, <900 LOC
│   └── npkvk_drv.c                          # sdk/npkdrv.h NPKDRV03 loop, handle table (u32 slot+gen -> Vk*), SCM_RIGHTS DMA-BUF export, bounded timeouts
├── src/                                     # 100% --extra-picky=no-wildx verified Nitpick TCB
│   ├── contracts/
│   │   ├── handles.npk                      # PORT-VK-01: Generation-counted handles (VkAdapterId, VkBufferId, VkImageId, VkSamplerId, VkPipelineId, VkSwapchainId)
│   │   ├── types_limits.npk                 # PORT-VK-01: VkFormat, VkUsageFlags, VkStageFlags2, VkAccessFlags2, VkImageLayout, DeviceCaps, VkLimits
│   │   ├── video_opcodes.npk                # WP-VK-31: Video & YCbCr opcodes 0x0500..0x05FF, VkVideoCaps
│   │   └── wire_opcodes.npk                 # PORT-VK-02: NPKVK01 batched command-stream packet headers, opcodes, & D-179 extern:"npkvk_drv" interface
│   ├── bridge/
│   │   ├── driver_supervisor.npk            # PORT-VK-02: nbridge::spawn_driver lifecycle, watchdog deadlines, stderr ring capture, clean reap/respawn
│   │   ├── telemetry_fault.npk              # WP-VK-28: VkFaultReport formatter (VK_EXT_device_fault ranges + stderr tail)
│   │   └── shm_arena.npk                    # PORT-VK-03: Sealed NPKDRV03 bulk region partitioner + SCM_RIGHTS external-memory fd mmap importer (with F_GET_SEALS / size check)
│   ├── memory/
│   │   ├── tlsf_allocator.npk               # PORT-VK-04: Pure-integer O(1) Two-Level Segregated Fit sub-allocator (fls/ffs bitmaps, bufferImageGranularity, dedicated fallback)
│   │   └── upload_ring.npk                  # PORT-VK-04: Timeline-fenced per-frame staging/uniform ring + nonCoherentAtomSize aligned flush calculator + hostImageCopy router
│   ├── spirv/
│   │   ├── spirv_builder.npk                # PORT-VK-05: Pure-Nitpick SPIR-V 1.6 word-stream builder (types, constants, scalarBlockLayout structs, GLSL.std.450 ops, CFG blocks)
│   │   ├── spirv_validator.npk              # PORT-VK-05: SPIR-V §2.4 11-section monotonicity, SSA dominance, ID < bound, & CVE-2026-40393 struct/CFG cap validator
│   │   ├── compute_helpers.npk              # WP-VK-26: LocalSizeId compute dispatch, prefix-sum & timestamp-query helper builders
│   │   └── builtin_shaders.npk              # PORT-VK-06: AOT-generated SPIR-V 1.6 modules for Slug 2026 curves, SDF rounded quads, Levien erf7 shadows, linear-light blit
│   ├── sync_graph/
│   │   ├── hazard_tracker.npk               # PORT-VK-07: Subresource state table & automatic VkImageMemoryBarrier2 / VkBufferMemoryBarrier2 hazard matrix (RAR/WAR/RAW/WAW)
│   │   └── render_graph.npk                 # PORT-VK-07: Topological pass DAG compiler, transient attachment aliasing, & Dynamic Rendering pass encoder
│   ├── encode/
│   │   ├── cmd_stream.npk                   # PORT-VK-08: Zero-syscall command-batch encoder (BeginRendering, BindPipeline, PushConstants, PushDescriptors, Draw*, Dispatch, Copy*)
│   │   ├── ycbcr_sampler.npk                # WP-VK-32: VkSamplerYcbcrConversion for NV12/P010 & shader-matrix fallback
│   │   ├── pipeline_cache.npk               # PORT-VK-09: Graphics & Compute pipeline state builders, inline ShaderModuleCreateInfo, & disk pipeline-cache persistence (XXH64/Zstd hook)
│   │   ├── dual_source_lcd.npk              # WP-VK-27: dualSrcBlend probe & subpixel LCD text PSO fallback
│   │   └── descriptor_table.npk             # PORT-VK-09: Push-descriptor encoder + generation-checked bindless sampled-image / storage-buffer table
│   ├── wsi/
│   │   ├── swapchain_wsi.npk                # PORT-VK-10: XCB/Headless WSI surface & swapchain manager, per-image present semaphores, 0x0 occlusion guard, resize recreate
│   │   └── dmabuf_export.npk                # PORT-VK-11: Offscreen VK_EXT_image_drm_format_modifier DMA-BUF exporter (the Wayland & KMS present path) & headless linear readback for golden-frame CI
│   └── api/
│       └── vulkan_ctx.npk                   # PORT-VK-12: Unified top-level VulkanContext facade consumed by npkrender-gui & standalone Nitpick compute/3D apps
└── tests/
    ├── test_spirv_val.npk                   # Valid & malformed SPIR-V 1.6 corpus (truncated words, OOB IDs, reversed sections, deep structs)
    ├── test_tlsf_granularity.npk            # 100,000-op deterministic TLSF alloc/free fuzz + bufferImageGranularity & nonCoherentAtomSize boundary proofs
    ├── test_sync2_barriers.npk              # Exhaustive RAR/WAR/RAW/WAW & layout-transition barrier synthesis tests
    ├── test_lavapipe_golden.npk             # Live end-to-end NPKDRV03 + Mesa Lavapipe offscreen triangle, SDF quad, & compute readback SHA-256 test
    ├── test_video_ycbcr.npk                 # YCbCr accuracy on lavapipe, decode conformance & hostile video packets
    └── test_driver_fault_survival.npk       # Injects SIGSEGV, infinite sleep, & hostile ring tail in npkvk_drv -> proves Nitpick TCB survives with 0 leaks
```

---

## 4. Deep Technical Specifications & Exact Mathematical Contracts

### 4.1 `NPKDRV03` Supervised Vulkan Wire Protocol (`PORT-VK-02` & `PORT-VK-03`)

`npkvulkan` layers its batched GPU protocol directly over Nitpick's standard `nbridge.npk` (`NPKDRV03`, magic `0x4E504B4452563033`, ABI v3):

```nitpick
extern:"npkvk_drv" = {
    func:vkdrv_handshake_caps = int64(Bridge->:b, int64:req_api_ver, uint8[]:env_block, int64:resp_bulk_off, Duration:within);
    func:vkdrv_submit_batch   = int64(Bridge->:b, uint8[]:cmd_batch, int64:timeline_signal, Duration:within);
    func:vkdrv_poll_timeline  = int64(Bridge->:b, int64:min_timeline_val, Duration:within);
    func:vkdrv_export_mem_shm = int64(Bridge->:b, int64:slab_slot, int64:size_bytes, int64:mem_flags, Duration:within);
    func:vkdrv_present_frame  = int64(Bridge->:b, int64:swapchain_slot, int64:img_idx, uint8[]:cmd_batch, Duration:within);
};
```

1. **`D-179` Interface Hash Verification**: `npkc` auto-generates `raw npkvk_drv_iface_hash()` using Nitpick's `D-179` FNV-1a seed **`0xCBF5DAE484222325`** and prime **`0x100000001B3`** over the canonical declaration strings (`vkdrv_handshake_caps=int64(int64,uint8[],int64);vkdrv_submit_batch=int64(uint8[],int64);...`). `driver/npkvk_drv.c` passes its `canon[]` table to `npkdrv_iface_hash(canon)` inside `npkdrv_init(&drv, expect_hash)`: any version skew fails at spawn (`EDriverSpawn`) before a single Vulkan command executes.
2. **What the Generated Stub and `nbridge` Fix (every design below follows from these)**:
   - **Bulk region ownership**: the stub marshals each call at bulk offset `0` (one 8-byte slot per scalar, two per slice, then the slice bytes, then the 8-aligned return word) and overwrites whatever was there. `shm_arena.npk` therefore reserves the front of the region for call marshalling (`CMD_AREA_BYTES`), starts the staging partition and `resp_bulk_off` after it, and `cmd_stream.npk` caps a batch so that slots + batch + return word fit inside it.
   - **Results are values, faults are errors**: a nonzero `WORK_COMPLETE` status becomes a bare `EDriverError` and the number is lost (only the stderr tail survives). `npkvk_drv` therefore answers `VK_TIMEOUT`, `VK_SUBOPTIMAL_KHR`, `VK_ERROR_OUT_OF_DATE_KHR` and `VK_ERROR_DEVICE_LOST` with status `0` and a negative or tagged `int64` return, and keeps nonzero status for refused input.
   - **One call in flight per `Bridge`**, and an expired `within` kills the child with `SIGKILL`: Vulkan timeouts inside the driver are always shorter than `within`.
   - **Empty child environment**: `spawn_driver` passes no `argv` and no `envp`. `env_block` carries an allowlisted set of `NAME=value\0` strings (`XDG_RUNTIME_DIR`, `DISPLAY`, `XAUTHORITY`, `VK_DRIVER_FILES`, `VK_ICD_FILENAMES`, `VK_INSTANCE_LAYERS`, `VK_LAYER_PATH`) that the driver applies with `setenv` before `dlopen("libvulkan.so.1")`.
   - Object creation, destruction and swapchain acquire are `cmd_batch` opcodes, not separate wire methods.
3. **Packed Command-Stream Batch Format (`cmd_batch`)**:
   - Every command inside `cmd_batch` is 8-byte aligned with a 64-bit header: `u16 opcode | u16 flags | u32 word_len` (in 32-bit words, `word_len >= 2`).
   - **Zero Pointers on Wire**: Every resource reference on the wire is a 64-bit packed handle `(gen: u32 << 32) | (slot: u32)`. `npkvk_drv.c` bounds-checks `slot < MAX_DRIVER_HANDLES` (`65,536`) and verifies `table[slot].gen == gen && table[slot].state == LIVE` before dereferencing the native `VkBuffer` / `VkImage` / `VkPipeline`. Forged or stale handles return status `NPKVK_ERR_BAD_HANDLE`, which reaches Nitpick as `EDriverError` with the code named on the stderr tail, rather than segfaulting.
   - **Single IPC Flush Per Frame**: A typical `npkrender-gui` frame (`4–12` instanced draw calls, `1–3` atlas shelf uploads, `2–4` `Synchronization2` barriers) encodes `~640–1,400` bytes into `cmd_batch` and crosses `vkdrv_present_frame` in **one** `EXEC_NOTIFY` -> `WORK_COMPLETE` round-trip (`< 18 us` on Linux x86_64).
4. **Zero-Copy Memory Sharing Waterfall (`PORT-VK-03`)**:
   - **Tier 1 (`VK_EXT_external_memory_dma_buf`)**: When `vkGetPhysicalDeviceExternalBufferProperties` reports `VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT` for the buffer usage with `VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT`, `npkvk_drv` allocates a `16–64 MiB` slab from a `HOST_VISIBLE` memory type with `VkExportMemoryAllocateInfo` and exports its fd via `vkGetMemoryFdKHR`. An `OPAQUE_FD` handle is never used here: outside Vulkan it may only be duplicated, closed or passed on, not `mmap`ed. The driver sends the fd in a packet of its own **after** `WORK_COMPLETE` (`nbridge`'s dispatch reads with `read()`, which discards `SCM_RIGHTS`), and Nitpick waits for the control socket, takes it with `nbridge`'s `recv_fd`, checks `lseek(fd, 0, SEEK_END) >= slab_size` and `mmap`s it (`MAP_SHARED`). CPU access is bracketed by `DMA_BUF_IOCTL_SYNC` (`0x40086200`, `START`/`END` with `READ`/`WRITE`). An exporter that refuses `mmap` selects Tier 2.
   - **Tier 2 (Universal `NPKDRV03` Sealed `Shm` Bulk Arena)**: Whenever an ICD refuses `HOST_VISIBLE` fd export (or on strict kernels without `DMA-BUF` mmap), `npkvulkan` uses a `32 MiB` sealed `nbridge::Shm` region (`F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL` guaranteed by `shm_create_sealed`!) already mapped into both processes at `INIT_REQ`: Nitpick writes vertices/glyphs/uniforms into the staging partition behind the call-marshalling area, and `npkvk_drv` issues `vkCopyMemoryToImage` (`VK_EXT_host_image_copy` in 1.4) or `memcpy` into its mapped `VkDeviceMemory` staging buffer (`0` extra syscalls!).

### 4.2 Pure-Nitpick Integer TLSF Memory Sub-Allocator (`PORT-VK-04`)

To eliminate driver `vkAllocateMemory` churn (`maxMemoryAllocationCount` can be as low as `4,096`) and keep per-frame work off the kernel allocation paths:

- **Two-Level Segregated Fit (`FL = 32` power-of-two classes `[2^7 .. 2^38]`, `SL = 16` linear subdivisions per class, `SL_LOG2 = 4`)**:
  - Mapping size `sz >= 128` to bin `(fl, sl)`:
    $$e = 63 - \text{clz64}(sz), \qquad fl = e - 7, \qquad sl = \left(sz \gg (e - 4)\right) \ \& \ 15$$
    Requests under `128` B are first rounded up to `128`, so `fl` runs `0..31`.
  - For allocation, round `sz` up by `(1 << (e - 4)) - 1` before mapping so every block in the chosen bin is guaranteed `>= sz`! Lookup is **`O(1)`** via `ctz32(sl_bitmap[fl] & (~0u << sl))`, falling back to `fl_next = ctz32(fl_bitmap & (~0u << (fl + 1)))`. Each mask is tested for zero before its `ctz32`, and `fl == 31` has no higher class (shifting a `uint32` by `32` traps `ShiftRange`).
  - Metadata lives entirely inside a Nitpick slab array (`TlsfNode[]` in Verified Nitpick RAM, never inline inside GPU-mapped memory where GPU writes or hostile driver code could corrupt allocator pointers!).
- **Segregated Linear vs Optimal Pools**:
  - Pool Class `LINEAR_HOST` (`VkBuffer` + linear staging) and Pool Class `OPTIMAL_DEVICE` (`VK_IMAGE_TILING_OPTIMAL` textures/attachments) allocate from **separate `VkDeviceMemory` slabs** by default, guaranteeing zero `bufferImageGranularity` page-aliasing conflicts even on Vulkan 1.3 devices with `128 KiB` granularity! When unified memory forces mixed placement, `align_buffer_image_granularity` rounds cross-type boundaries to `DeviceCaps.buf_img_granularity` (`<= 4,096` B in Vulkan 1.4).
- **Non-Coherent Flush Clamping**: On heaps lacking `HOST_COHERENT_BIT`, `align_non_coherent_flush` rounds `[off, off + len]` outward to `nonCoherentAtomSize` and clamps the upper edge to `slab_size_bytes` (formally proven `SAFE` in Section 7!).

### 4.3 Pure-Nitpick SPIR-V 1.6 Builder & Structural Validator (`PORT-VK-05`)

- **Zero C++ Shader Toolchain**: Every built-in GUI shader (Slug 2026 curve decoder, SDF rounded quad/border, Raph Levien `erf7` analytical box shadow, linear-light glyph/sprite compositor, backdrop blur) is constructed deterministically at build or init time by `src/spirv/spirv_builder.npk`, emitting 32-bit little-endian SPIR-V 1.6 words (`Magic = 0x07230203`, `Version = 0x00010600`, `Generator = 0`: the high 16 bits of that word are a tool ID assigned by the Khronos registry in `spir-v.xml`, so it stays `0` until Nitpick registers one).
- **Mandatory 11-Section Logical Order Validator (`spirv_validator.npk`)**: Every SPIR-V blob (whether built internally or loaded by a user application / the `npkshader` compiler) MUST pass `validate_spirv_module` before reaching `npkvk_drv`:
  1. `words.len >= 5` and `words.len <= 1,048,576` (`4 MiB` hard cap); `words[0] == 0x07230203`; `0x00010000 <= words[1] <= 0x00010600` with the top and bottom bytes `0`; `2 <= words[3] <= 4,194,303`; `words[4] == 0`.
  2. Linear instruction walk verifies `word_cnt = inst_w0 >> 16 >= 1` and `pc + word_cnt <= words.len`.
  3. Monotonic section state machine (`1: OpCapability` -> `2: OpExtension` -> `3: OpExtInstImport` -> `4: OpMemoryModel` [exactly 1!] -> `5: OpEntryPoint` -> `6: OpExecutionMode*` -> `7: Debug` -> `8: Annotations/Decorations` -> `9: Types/Constants/Globals` -> `10: Function Decls` -> `11: Function Bodies`).
  4. Single-assignment ID bitset/table check (`0 < result_id < id_bound`, defined before use except where SPIR-V allows a forward reference: `OpEntryPoint`, `OpExecutionMode*`, `OpName`/`OpMemberName`, annotation targets, `OpTypeForwardPointer`, block labels in branches and merges, `OpPhi` operands, and forward function calls), CFG structured-merge depth `<= 64`, and struct member count `<= 128` with explicit `Offset` decorations (blocking `CVE-2026-40393` class stack overflows).

---

## 5. Frozen 12-Port Contract (`PORT-VK-01..12`)

| Port ID | Module Path | Exported Types & Functions | Consumers |
| :--- | :--- | :--- | :--- |
| **`PORT-VK-01`** | `src/contracts/handles.npk`, `src/contracts/types_limits.npk` | `VkBufferId`, `VkImageId`, `VkSamplerId`, `VkPipelineId`, `VkSwapchainId` (`{ int32:slot; uint32:gen; }`), `VkFormat`, `VkStageFlags2`, `VkAccessFlags2`, `VkImageLayout`, `DeviceCaps`, `VkLimits` | All `npkvulkan` tracks & `npkrender-gui` |
| **`PORT-VK-02`** | `src/contracts/wire_opcodes.npk`, `src/bridge/driver_supervisor.npk` | `extern:"npkvk_drv"`, `VkVideoCaps` and the video opcodes (`src/contracts/video_opcodes.npk`), `DriverSupervisor`, `spawn_vk_driver`, `check_driver_health`, `reap_vk_driver`, `VkFaultReport` (captures `VK_EXT_device_fault` + stderr tail) | `PORT-VK-03`, `PORT-VK-08`, `PORT-VK-12` |
| **`PORT-VK-03`** | `src/bridge/shm_arena.npk` | `SharedGpuSlab`, `alloc_ring_batch_slice`, `import_exported_dmabuf_slab`, `verify_shm_seals_and_extent` | `PORT-VK-04`, `PORT-VK-08`, `PORT-VK-11` |
| **`PORT-VK-04`** | `src/memory/tlsf_allocator.npk`, `src/memory/upload_ring.npk` | `TlsfPool`, `tlsf_alloc`, `tlsf_free`, `FrameUploadRing`, `stage_bytes`, `stage_image_rect`, `align_buffer_image_granularity`, `align_non_coherent_flush` | `PORT-VK-08`, `PORT-VK-12` |
| **`PORT-VK-05`** | `src/spirv/spirv_builder.npk`, `src/spirv/spirv_validator.npk` | `SpirvBuilder`, `emit_header_1_6`, `op_type_*`, `op_decorate_*`, `validate_spirv_module`, `SpirvValError` | `PORT-VK-06`, `PORT-VK-09` |
| **`PORT-VK-06`** | `src/spirv/builtin_shaders.npk` | `build_slug_curve_shader_spv`, `build_sdf_rrect_shader_spv`, `build_levien_shadow_shader_spv`, `build_linear_blit_shader_spv`, `build_blur_shader_spv` | `PORT-VK-09`, `npkrender-gui` |
| **`PORT-VK-07`** | `src/sync_graph/hazard_tracker.npk`, `src/sync_graph/render_graph.npk` | `ResourceStateTable`, `synth_sync2_barrier`, `RenderGraph`, `add_graphics_pass`, `add_compute_pass`, `add_transfer_pass`, `compile_render_graph` | `PORT-VK-12` |
| **`PORT-VK-08`** | `src/encode/cmd_stream.npk` | `CmdEncoder`, `cmd_begin_rendering`, `cmd_end_rendering`, `cmd_bind_pipeline`, `cmd_push_constants`, `cmd_push_descriptors`, `cmd_draw_indexed_instanced`, `cmd_dispatch`, `cmd_pipeline_barrier2` | `PORT-VK-07`, `PORT-VK-12` |
| **`PORT-VK-09`** | `src/encode/pipeline_cache.npk`, `src/encode/descriptor_table.npk` | `GraphicsPipelineDesc`, `ComputePipelineDesc`, `PipelineRegistry`, `BindlessTextureTable`, `serialize_pipeline_cache_blob` | `PORT-VK-12`, `npkrender-gui` |
| **`PORT-VK-10`** | `src/wsi/swapchain_wsi.npk` | `WsiSurfaceDesc` (XCB, Headless), `SwapchainState`, `acquire_next_image_bounded`, `present_bounded`, `recreate_swapchain_on_resize` | `PORT-VK-12`, `npkrender-gui` |
| **`PORT-VK-11`** | `src/wsi/dmabuf_export.npk` | `DmaBufExportPlane`, `export_offscreen_dmabuf`, `readback_headless_rgba8` (for `lavapipe` golden-frame CI) | `PORT-VK-12`, `npkrender-gui`, Wayland `zwp_linux_dmabuf_v1` |
| **`PORT-VK-12`** | `src/api/vulkan_ctx.npk` | `VulkanContext`, `vk_init`, `vk_create_buffer`, `vk_create_image`, `vk_upload_image_region`, `vk_begin_frame`, `vk_submit_and_present`, `vk_readback_frame`, `vk_shutdown` | `npkrender-gui`, `npkgui`, standalone apps |

---

## 6. Parallel Zero-Collision Work-Package Breakdown (`32` WPs Across 6 Tracks)

Once Phase 0 (`WP-VK-01..03`) freezes `src/contracts/*`, **6 parallel worker seats (`Track A..F`)** execute simultaneously with **zero shared writable file paths**:

| WP ID | Track | Exclusive Writable File Path(s) | Exact Deliverable & Technical Invariants | Depends On | Gate(s) |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **`WP-VK-01`** | **Phase 0** | `nitpick.toml`, `src/contracts/handles.npk`, `src/contracts/types_limits.npk` | Generation-counted `(slot, gen)` handles, Vulkan 1.3/1.4 format/stage2/access2/layout enums, `DeviceCaps`, `VkLimits`, zero `DEF-235` banned identifiers. | — | `AT-VK-01` |
| **`WP-VK-02`** | **Phase 0** | `src/contracts/wire_opcodes.npk`, `driver/npkvk_wire_abi.h` | Matching Nitpick & C11 packed 8-byte-aligned command-stream opcodes (`0x0100..0x04FF`; `0x0500..0x05FF` is reserved for `WP-VK-31`), error status codes, and `extern:"npkvk_drv"` block (`D-179` FNV-1a interface hash). | `WP-VK-01` | `AT-VK-02` |
| **`WP-VK-03`** | **Phase 0** | `scripts/verify_seed.sh`, `scripts/build_npk.sh` | Automated `--extra-picky=no-wildx` builder + Phase-0 `-O0 == -O2` static ELF & `SROA -> ikos-pp -> ikos-analyzer` `SAFE` gate runner. | `WP-VK-02` | `AT-VK-03` |
| **`WP-VK-04`** | **Track A** *(Driver & Bridge)* | `driver/vk_dispatch_min.h` | Self-contained C11 Vulkan 1.3/1.4 loader shim (`dlopen("libvulkan.so.1")` + `vkGetInstanceProcAddr` / `vkGetDeviceProcAddr`), zero SDK header build dependency if system lacks `<vulkan/vulkan.h>`. | `WP-VK-02` | `AT-VK-04` |
| **`WP-VK-05`** | **Track A** *(Driver & Bridge)* | `driver/npkvk_drv.c`, `scripts/build_driver.sh` | `< 1,400`-LOC C11 `sdk/npkdrv.h` `NPKDRV03` daemon: `npkdrv_init` hash check, Vulkan 1.4/1.3 instance+device init (`dynamicRendering`, `synchronization2`, `timelineSemaphore`, `scalarBlockLayout`, `maintenance4` for `LocalSizeId`, `maintenance5`, `pushDescriptor`, `hostImageCopy`, `device_fault`), `65,536`-slot generation-checked handle table, command-batch interpreter, bounded timeouts. Opcodes `0x0500..0x05FF`, the extra device extensions and the decode queue go through a hook table declared in `npkvk_wire_abi.h`; until `WP-VK-31` fills it, they answer "unsupported". `build_driver.sh` compiles every `driver/*.c`. | `WP-VK-04` | `AT-VK-05`, `AT-VK-06` |
| **`WP-VK-06`** | **Track A** *(Driver & Bridge)* | `src/bridge/driver_supervisor.npk` | Nitpick `DriverSupervisor`: `nbridge::spawn_driver`, capability handshake unmarshaling into `DeviceCaps`, deadline watchdog, stderr diagnostic ring reader, poison/reap state machine. | `WP-VK-02` | `AT-VK-06` |
| **`WP-VK-07`** | **Track A** *(Driver & Bridge)* | `src/bridge/shm_arena.npk` | Sealed `NPKDRV03` bulk region slicer (call-marshalling area + staging partitions) + optional `SCM_RIGHTS` `DMA-BUF` external-memory `mmap` importer with fd-size verification and `DMA_BUF_IOCTL_SYNC` bracketing (`VkExternalMemoryProperties` gated). | `WP-VK-06` | `AT-VK-07` |
| **`WP-VK-08`** | **Track B** *(TLSF & Memory)* | `src/memory/tlsf_allocator.npk` | Pure-integer `O(1)` TLSF sub-allocator (`FL=32, SL=16`, `clz64`/`ctz32` free bitmaps, segregated `LINEAR_HOST` vs `OPTIMAL_DEVICE` pools, `align_buffer_image_granularity`, `VkMemoryDedicatedRequirements` bypass). | `WP-VK-01` | `AT-VK-08`, `AT-VK-09` |
| **`WP-VK-09`** | **Track B** *(TLSF & Memory)* | `src/memory/upload_ring.npk` | Timeline-semaphore fenced `N`-frame ring allocator for dynamic vertices/uniforms/glyph shelves, `align_non_coherent_flush`, and `VK_EXT_host_image_copy` vs `vkCmdCopyBufferToImage2` router. | `WP-VK-07`, `WP-VK-08` | `AT-VK-10` |
| **`WP-VK-10`** | **Track B** *(TLSF & Memory)* | `tests/test_tlsf_granularity.npk` | `100,000`-op deterministic PRNG alloc/free/coalesce torture test + `4,096` B (1.4) and `131,072` B (1.3) granularity & `nonCoherentAtomSize` boundary assertions. | `WP-VK-09` | `AT-VK-08..10` |
| **`WP-VK-11`** | **Track C** *(SPIR-V 1.6)* | `src/spirv/spirv_builder.npk` | Pure-Nitpick SPIR-V 1.6 word emitter: 5-word header, types (`Void`, `Bool`, `Int`, `Float`, `Vector`, `Matrix`, `Image`, `SampledImage`, `Array`, `RuntimeArray`, `Struct`), `scalarBlockLayout` `Offset`/`Block`/`DescriptorSet`/`Binding`/`PushConstant` decorations, `GLSL.std.450` extended instructions, structured `OpSelectionMerge`/`OpLoopMerge`. | `WP-VK-01` | `AT-VK-11` |
| **`WP-VK-12`** | **Track C** *(SPIR-V 1.6)* | `src/spirv/spirv_validator.npk` | Pure-Nitpick SPIR-V 1.6 structural validator: 11-section monotonicity, word-count bounds, SSA single-assignment & dominance check, `id < bound`, struct member cap (`<= 128`, defeating `CVE-2026-40393`), push-constant size check vs `DeviceCaps`. | `WP-VK-11` | `AT-VK-12` |
| **`WP-VK-13`** | **Track C** *(SPIR-V 1.6)* | `src/spirv/builtin_shaders.npk` | Built-in AOT SPIR-V 1.6 vertex & fragment shaders for `npkrender-gui`: (1) Slug 2026 quadratic Bézier + band coverage (`RGBA16I` / `RG16UI` + `0.5 px` dynamic dilation), (2) SDF rounded rect + per-side border + gradient, (3) Raph Levien `erf7` box shadow, (4) linear-light `R8Unorm`/LCD text and encoded-space `Bgra8Premul` image quad compositor, (5) dual-Kawase backdrop blur. | `WP-VK-12` | `AT-VK-13` |
| **`WP-VK-14`** | **Track C** *(SPIR-V 1.6)* | `tests/test_spirv_val.npk` | Valid & hostile SPIR-V test suite verifying 100% acceptance of built-in shaders (and `spirv-val` parity when installed) + 100% rejection of 24 malformed/CVE-class binaries. | `WP-VK-13` | `AT-VK-12`, `AT-VK-13` |
| **`WP-VK-15`** | **Track D** *(Sync2 & Graph)* | `src/sync_graph/hazard_tracker.npk` | Per-buffer and per-image-subresource state table (last write `stage2`/`access2`, the union of reader stages since that write, the stage/access scopes that write is already visible to, `layout`) + `synth_sync2_barrier` (a read is elided only when the last write is already visible to its stage and access, otherwise it gets a barrier from that write; `WAR` execution-only from every reader stage; `RAW`/`WAW`/layout full `VkImageMemoryBarrier2`/`VkBufferMemoryBarrier2`; a layout transition counts as a write). | `WP-VK-01` | `AT-VK-14` |
| **`WP-VK-16`** | **Track D** *(Sync2 & Graph)* | `src/sync_graph/render_graph.npk` | Acyclic render-graph builder & compiler: dead-pass culling, transient attachment TLSF memory aliasing, batched `VkDependencyInfo` barrier injection before `CmdBeginRendering` / `CmdDispatch`. | `WP-VK-08`, `WP-VK-15`, `WP-VK-18` | `AT-VK-15` |
| **`WP-VK-17`** | **Track D** *(Sync2 & Graph)* | `tests/test_sync2_barriers.npk` | Exhaustive hazard-matrix unit suite + multi-pass GUI render graph (`AtlasUpload -> ShadowPass -> MainDynamicRender -> BlurPass -> PresentTransition`) verification. | `WP-VK-16` | `AT-VK-14`, `AT-VK-15` |
| **`WP-VK-18`** | **Track E** *(Encode & Pipe)* | `src/encode/cmd_stream.npk` | Zero-syscall command-stream serializer writing aligned opcodes into a Nitpick-owned batch buffer capped to the wire's call-marshalling area (`BeginRendering`, `EndRendering`, `SetViewportScissor`, `BindPipeline`, `PushConstants`, `PushDescriptors`, `BindIndexVertex`, `Draw*`, `Dispatch`, `Copy*`, `PipelineBarrier2`). | `WP-VK-02` | `AT-VK-16` |
| **`WP-VK-19`** | **Track E** *(Encode & Pipe)* | `src/encode/pipeline_cache.npk` | Graphics & Compute PSO descriptors (premultiplied `SrcOver` & dual-source LCD subpixel blend states, depth-test `GREATER_OR_EQUAL` for front-to-back opaque UI quads!), inline `VkShaderModuleCreateInfo` (1.4), and versioned disk `VkPipelineCache` blob serializer with an `XXH64` checksum (`npkcompress` `PORT-CMP-03`, wired by `PORT-RINT-01`) and an equality check of `vendorID`, `deviceID` and `pipelineCacheUUID` against the live device (`deviceID` is `0` on `lavapipe`, so zero is a legal value). | `WP-VK-02`, `WP-VK-12` | `AT-VK-17` |
| **`WP-VK-20`** | **Track E** *(Encode & Pipe)* | `src/encode/descriptor_table.npk` | Vulkan 1.4 Push Descriptor (`vkCmdPushDescriptorSet`) encoder + generation-validated bindless texture/sampler array manager (`Set 1`) with timeline-deferred slot recycling. | `WP-VK-18` | `AT-VK-18` |
| **`WP-VK-21`** | **Track F** *(WSI & Readback)* | `src/wsi/swapchain_wsi.npk` | WSI surface & swapchain lifecycle (`VK_KHR_xcb_surface`, `VK_EXT_headless_surface`; an X11 `XID` is server-global, but `VK_KHR_wayland_surface` needs `wl_display*`/`wl_surface*` in the driver's own process, so Wayland windows present through `PORT-VK-11`): `VK_FORMAT_B8G8R8A8_UNORM` images with an additional `VK_FORMAT_B8G8R8A8_SRGB` view (`VK_KHR_swapchain_mutable_format`), `FIFO` / `MAILBOX` pacing, per-swapchain-image present binary semaphores, `0 x 0` extent / occlusion skip, bounded `Acquire`/`Present` timeouts, clean `OUT_OF_DATE` / `SUBOPTIMAL` recreate. | `WP-VK-02`, `WP-VK-06` | `AT-VK-19`, `AT-VK-20` |
| **`WP-VK-22`** | **Track F** *(WSI & Readback)* | `src/wsi/dmabuf_export.npk` | Offscreen `VK_EXT_image_drm_format_modifier` single-plane/multi-plane `DMA-BUF` fd exporter (`pPlaneLayouts->size = 0` import compliance), committed by `npkgui` on its own `wl_surface` via `zwp_linux_dmabuf_v1` after `vkdrv_poll_timeline` reports the frame complete + deterministic `VK_EXT_headless_surface` / offscreen `Bgra8Premul` readback into `Shm`. | `WP-VK-07`, `WP-VK-21` | `AT-VK-21` |
| **`WP-VK-23`** | **Integration** | `src/api/vulkan_ctx.npk` | Unified `VulkanContext` facade wiring `DriverSupervisor`, `SharedGpuSlab`, `TlsfPool`, `FrameUploadRing`, `SpirvValidator`, `RenderGraph`, `PipelineRegistry`, and `SwapchainState` with deterministic drop/reap ordering. | `WP-VK-05`, `WP-VK-07`, `WP-VK-09`, `WP-VK-13`, `WP-VK-16`, `WP-VK-19`, `WP-VK-20`, `WP-VK-22` | `AT-VK-22` |
| **`WP-VK-24`** | **Integration** | `tests/test_lavapipe_golden.npk`, `scripts/run_lavapipe_ci.sh` | Live Mesa `lavapipe` headless Vulkan 1.4 CI test: compiles built-in SPIR-V 1.6 shaders, renders opaque depth-culled + SDF rounded quads + Levien shadow + Slug quadratic curve glyph, reads back `Bgra8Premul`, verifies exact SHA-256 & `-O0 == -O2` parity. | `WP-VK-23` | `AT-VK-22`, `AT-VK-23` |
| **`WP-VK-25`** | **Integration** | `tests/test_driver_fault_survival.npk` | Hostile GPU driver fault-injection harness: triggers (a) child `SIGSEGV`, (b) `sleep(10)` hang past `50 ms` deadline, (c) corrupted `NPKDRV03` ring `tail`, and (d) simulated `VK_ERROR_DEVICE_LOST` -> verifies Nitpick process catches `EDriverFault` / `EDriverDeadline` / `EDriverProtocol` / `EDriverError` with `0` memory/fd leaks! | `WP-VK-23` | `AT-VK-24` |
| **`WP-VK-26`** | **Polish & Proof** | `src/spirv/compute_helpers.npk` | Helper builders for 1D/2D compute dispatches (`LocalSizeId` per Vulkan 1.3/1.4 deprecation of `WorkgroupSize`), storage-buffer prefix sums, and GPU timestamp queries (`timestampComputeAndGraphics` guaranteed in 1.4). | `WP-VK-12`, `WP-VK-23` | `AT-VK-13` |
| **`WP-VK-27`** | **Polish & Proof** | `src/encode/dual_source_lcd.npk` | Optional `dualSrcBlend` capability probe + 2-attachment/dual-source subpixel LCD text PSO fallback (gracefully degrading to luminance-weighted `R8Unorm` linear blend when `dualSrcBlend == false`). | `WP-VK-19` | `AT-VK-17` |
| **`WP-VK-28`** | **Polish & Proof** | `src/bridge/telemetry_fault.npk` | Structured `VkFaultReport` formatter parsing `VK_EXT_device_fault` vendor address ranges + last 4 KiB of `npkvk_drv` `stderr` diagnostic ring for `npkrender-gui` failover logs. | `WP-VK-06` | `AT-VK-24` |
| **`WP-VK-29`** | **Polish & Proof** | `roadmap/MILESTONES.md` | Machine-verified gate checklist recording Z3/`npkprove` obligations, NIKOS `0`-unsafe SQLite summaries, and `lavapipe` golden frame hashes. | `WP-VK-24`, `WP-VK-25`, `WP-VK-32` | `AT-VK-01..26` |
| **`WP-VK-30`** | **Polish & Proof** | `README.md` | Complete API quickstart, `D-149` supervision diagram, Vulkan 1.4/1.3 capability matrix, and `npkrender-gui` integration examples. | `WP-VK-29` | `AT-VK-24` |
| **`WP-VK-31`** | **Track A** *(Driver & Bridge)* | `src/contracts/video_opcodes.npk`, `driver/npkvk_video_abi.h`, `driver/npkvk_video.c` | Vulkan Video decode behind `NPKDRV03`, in its own `< 900`-LOC C11 file: opcodes `0x0500..0x05FF` to query `VkVideoCaps`, create and destroy a session with its memory and DPB images, update session parameters, decode one frame, and create a YCbCr conversion. `VkVideoCaps` holds the codec mask (H.264, H.265, AV1, VP9), extent limits, `maxDpbSlots`, `maxActiveReferencePictures`, bitstream offset/size alignments, and whether DPB and output images coincide. The driver bounds-checks every offset, count and slot against the bitstream slab and the session's own limits before it fills a `StdVideo*` struct; a device without a decode queue reports codec mask `0`. Decode-to-graphics hand-off uses a queue-family ownership transfer and the timeline semaphore. | `WP-VK-05`, `WP-VK-07` | `AT-VK-26` |
| **`WP-VK-32`** | **Track E** *(Encode & Pipe)* | `src/encode/ycbcr_sampler.npk`, `tests/test_video_ycbcr.npk` | `VkSamplerYcbcrConversion` client for `NV12` (`G8_B8R8_2PLANE_420_UNORM`) and `P010` (`G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16`): BT.601/709/2020 matrix, narrow/full range, chroma siting. Such a sampler must be an immutable sampler of its set layout, so it takes its own push-descriptor layout and PSO key, never the bindless table. Falls back to two plane views and a shader matrix when `samplerYcbcrConversion` or the format feature is missing. | `WP-VK-19`, `WP-VK-20`, `WP-VK-23`, `WP-VK-31` | `AT-VK-25`, `AT-VK-26` |

*(Note: `WP-VK-04..22` partition across 6 concurrent tracks with strict single-writer file ownership—zero merge collisions.)*

---

## 7. Machine-Checkable Acceptance Gates (`AT-VK-01..26`)

1. **`AT-VK-01` (Zero-Wildx & Keyword Hygiene)**: 100% of `src/**/*.npk` and `tests/**/*.npk` compile under `npkc --extra-picky=no-wildx` with `0` warnings and `0` `DEF-235` reserved-keyword violations.
2. **`AT-VK-02` (`D-179` Wire Hash Lockstep)**: `raw npkvk_drv_iface_hash()` in Nitpick equals `npkdrv_iface_hash(canon)` in `driver/npkvk_drv.c` bit-for-bit; mutating one parameter type triggers immediate `EDriverSpawn` handshake refusal.
3. **`AT-VK-03` (NIKOS Soundness Proof)**: All pure validator, TLSF, and barrier modules pass `SROA -> ikos-pp -> ikos-analyzer -d=var-pack-dbm-congruence -a=boa -a=dbz -a=nullity -a=prover` with `0` errors and `0` warnings (`SAFE`).
4. **`AT-VK-04` (Zero Build-Time Vulkan SDK Hard Dependency)**: `scripts/build_driver.sh` compiles `driver/npkvk_drv.c` cleanly with `-Wall -Wextra -Werror -std=c11` using `driver/vk_dispatch_min.h` and `sdk/npkdrv.h` alone.
5. **`AT-VK-05` (Vulkan 1.4 / 1.3 Negotiation)**: `npkvk_drv` negotiates Vulkan 1.4 on Mesa 25+ (`lavapipe`/RADV/ANV/NVK) and falls back cleanly to Vulkan 1.3 when 1.4 is absent, accurately populating `DeviceCaps`.
6. **`AT-VK-06` (Generation-Checked Driver Handle Table)**: Submitting a forged or retired `(slot, gen)` handle in `cmd_batch` returns `EDriverError` (`NPKVK_ERR_BAD_HANDLE` on the stderr tail) in `< 1 ms` with `0` invalid pointer dereferences in `npkvk_drv` under ASan/UBSan.
7. **`AT-VK-07` (Sealed `Shm` & Verified External-FD Mapping)**: `shm_seal_holds` confirms `F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL` on the `NPKDRV03` bulk region; `DMA-BUF` export checks `VkExternalMemoryProperties` first and falls back cleanly to `Shm` staging.
8. **`AT-VK-08` (`O(1)` TLSF Coalescing & Zero Fragmentation Leak)**: `100,000` random allocations/frees coalesce back to a single free root block of exact initial slab size with `0` leaked bytes.
9. **`AT-VK-09` (`bufferImageGranularity` Compliance)**: Linear and optimal allocations either reside in segregated slabs or satisfy `align_buffer_image_granularity` (`4,096` B in 1.4; `131,072` B simulated 1.3) checked by the allocator's own assertion on every bind (granularity aliasing is not a valid-usage error, so the validation layer does not report it).
10. **`AT-VK-10` (`nonCoherentAtomSize` Clamping)**: `align_non_coherent_flush` rounds `[off, len]` to `atom_sz` and clamps strictly `<= slab_size` at tail boundaries (`0` `VUID-VkMappedMemoryRange-size-01390` errors).
11. **`AT-VK-11` (Pure-Nitpick SPIR-V 1.6 Determinism)**: All built-in shaders emit identical byte-for-byte SPIR-V 1.6 binaries under `-O0` and `-O2` with zero external C++ compiler calls.
12. **`AT-VK-12` (SPIR-V Structural & `CVE-2026-40393` Defense)**: `validate_spirv_module` rejects 24/24 malformed binaries (bad magic, truncated instruction words, reversed §2.4 sections, `result_id >= bound`, `> 128` struct fields, `> 64` merge nesting).
13. **`AT-VK-13` (Khronos `spirv-val` / Mesa NIR Acceptance)**: Every SPIR-V 1.6 module produced by `builtin_shaders.npk` and `compute_helpers.npk` compiles into a live Vulkan 1.4 PSO on Mesa `lavapipe` with `0` validation errors.
14. **`AT-VK-14` (`Synchronization2` Hazard Matrix Exactness)**: `synth_sync2_barrier` elides a barrier only for reads whose stage and access the last write is already visible to, covers a second reader in a new stage with a barrier from that write (`W -> R(vertex) -> R(fragment)`), emits `0`-access execution barriers on `WAR` from all reader stages, and emits exact `srcAccessMask`/`dstAccessMask` + layout transitions on `RAW`/`WAW`.
15. **`AT-VK-15` (Render-Graph Dead-Pass Culling & Transient Aliasing)**: Unused render passes are culled and non-overlapping transient color/blur attachments reuse TLSF memory without `VUID-vkCmdPipelineBarrier2-*` hazards.
16. **`AT-VK-16` (Single-IPC-Flush Command Batching)**: Recording `1,000` draw/state commands performs `0` syscalls during encoding and submits via exactly `1` `NPKDRV03` `EXEC_NOTIFY` packet.
17. **`AT-VK-17` (Inline `Maintenance5` PSO & Pipeline Cache Integrity)**: Corrupted disk pipeline-cache blobs fail the `XXH64` check and rebuild cleanly without forwarding corrupt bytes to `vkCreatePipelineCache`.
18. **`AT-VK-18` (Timeline-Safe Bindless & Push Descriptors)**: Texture slots are never recycled until `completed_timeline_val >= retire_timeline_val` (defeating `CVE-2026-5281` UAF class).
19. **`AT-VK-19` (Per-Swapchain-Image Semaphore Isolation)**: `SwapchainState` allocates `image_count` dedicated present binary semaphores (`0` semaphore-reuse validation errors during rapid resize).
20. **`AT-VK-20` (Zero Infinite WSI Stalls)**: Minimized (`0 x 0`) or occluded windows skip acquire immediately, and all `vkAcquireNextImageKHR` / semaphore waits enforce finite deadlines (shorter than the call's `<= 50 ms` `within`).
21. **`AT-VK-21` (`DMA-BUF` Modifier & Headless Readback)**: Offscreen `Bgra8Premul` readback and `DMA-BUF` export respect row pitch and `pPlaneLayouts->size == 0` import rules.
22. **`AT-VK-22` (End-to-End Lavapipe Golden Frame)**: `test_lavapipe_golden.npk` renders the reference UI + Slug curve + SDF shadow scene on CPU Vulkan 1.4 with exact SHA-256 match across `-O0` and `-O2`.
23. **`AT-VK-23` (Zero Vulkan Validation Layer Warnings)**: Running the full `tests/*` suite under `VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation` (forwarded to `npkvk_drv` in the handshake's `env_block`) emits `0` errors and `0` warnings.
24. **`AT-VK-24` (`D-149` Driver Crash & Hang Survival)**: Killing `npkvk_drv` with `SIGSEGV`, hanging it past deadline, or poisoning ring `tail` returns `EDriverFault` / `EDriverDeadline` / `EDriverProtocol` cleanly to Nitpick with `0` leaked fds or `Shm` mappings.
25. **`AT-VK-25` (YCbCr Sampling Accuracy)**: On `lavapipe`, `NV12` and `P010` test patterns sampled through `VkSamplerYcbcrConversion` and through the shader-matrix fallback both stay within `1/255` per channel of the ITU-R float64 reference, for every matrix and range.
26. **`AT-VK-26` (Vulkan Video Decode & Refusal)**: On a device with a decode queue, short H.264, H.265 and AV1 conformance streams decode bit-exactly to their published frame checksums; on one without, the test says it skipped decode, and `VkVideoCaps` reports codec mask `0`. On every device, out-of-range slots, offsets, sizes and stale session handles are refused with `0` ASan/UBSan reports in `npkvk_drv`.

---

## 8. Live-Verified Phase-0 Nitpick Seed (`npkc --extra-picky=no-wildx` + NIKOS `SAFE`)

The following Phase-0 seed (`npkvulkan_seed.npk`) was compiled and formally verified live on **2026-12-27** against:
- **`npkc --extra-picky=no-wildx`** (commits `3f8b455` and `2ab8d2c`) -> static zero-libc ELFs at `-O0` and `-O2` both exited with code **`0`**.
- **NIKOS (`opt SROA` -> `ikos-pp -opt=basic` -> `ikos-analyzer -d=var-pack-dbm-congruence -a=boa -a=dbz -a=nullity -a=prover`)** -> **`63` checks: `34` ok, `29` unreachable, `0` errors, `0` warnings**. This covers the calls the harness makes with fixed arguments, not every input, and NIKOS does not model Nitpick traps such as `IntOverflow`; discharge `npkc --obligations` for those.

```nitpick
// Phase-0 Executable Seed & NIKOS Formal Soundness Harness for npkvulkan (shaglama/npkvulkan).
mod:npkvulkan_seed;

pub fixed uint32:SPIRV_MAGIC_LE      = 119734787u32; // 0x07230203
pub fixed uint32:SPIRV_VER_1_0       = 65536u32;     // 0x00010000
pub fixed uint32:SPIRV_VER_1_6       = 67072u32;     // 0x00010600
pub fixed uint32:SPIRV_MAX_ID_BOUND  = 4194303u32;   // SPIR-V universal limit on the ID bound

#[derive(Copy)] pub struct:VkDeviceHandle   = { int64:slot; uint32:gen; };
#[derive(Copy)] pub struct:VkBufferHandle   = { int64:slot; uint32:gen; };
#[derive(Copy)] pub struct:VkImageHandle    = { int64:slot; uint32:gen; };
#[derive(Copy)] pub struct:VkPipelineHandle = { int64:slot; uint32:gen; };

// 1. Pure-Nitpick SPIR-V 1.6 Header & Instruction Bounds Validator (defeats malformed shader OOB/stack-overflow CVEs like CVE-2026-40393).
pub func:validate_spirv_inst = bool(uint32:magic, uint32:ver, uint32:id_bound, uint32:inst_word0, uint32:rem_words, uint32:res_id, int64:prev_sec, int64:curr_sec) pure never fails {
    if (magic != 119734787u32) { pass false; }
    // Version word is `0x00MMmm00`: the low byte must be zero, and only 1.0 .. 1.6 are accepted.
    if ((ver < 65536u32) || (ver > 67072u32) || ((ver & 255u32) != 0u32)) { pass false; }
    if ((id_bound < 2u32) || (id_bound > 4194303u32)) { pass false; }
    uint32:word_cnt = inst_word0 >> 16u32;
    if ((word_cnt < 1u32) || (word_cnt > rem_words)) { pass false; }
    if (res_id >= id_bound) { pass false; }
    // SPIR-V §2.4 logical layout sections 1..11 must be monotonically non-decreasing.
    if ((prev_sec < 1i64) || (curr_sec < prev_sec) || (curr_sec > 11i64)) { pass false; }
    pass true;
};

// 2. Integer TLSF Sub-Allocator `bufferImageGranularity` & `nonCoherentAtomSize` Alignment Invariants.
pub func:align_buffer_image_granularity = int64(int64:offset_bytes, int64:granularity, bool:crosses_linear_optimal) pure never fails {
    int64:safe_off = is (offset_bytes < 0i64) : 0i64 : (is (offset_bytes > 17179869184i64) : 17179869184i64 : offset_bytes);
    if (!crosses_linear_optimal) { pass safe_off; }
    // Vulkan 1.4 guarantees max bufferImageGranularity <= 4096 (131072 in Vulkan 1.3); must be power of two in [1, 131072].
    int64:g = is (granularity <= 1i64) : 1i64 : (is (granularity > 131072i64) : 131072i64 : granularity);
    int64:rem = safe_off % g;
    if (rem == 0i64) { pass safe_off; }
    pass (safe_off + (g - rem));
};

#[derive(Copy)]
pub struct:FlushSpan = {
    int64:aligned_off;
    int64:aligned_len;
};

pub func:align_non_coherent_flush = FlushSpan(int64:raw_off, int64:raw_len, int64:atom_sz, int64:heap_sz) pure never fails {
    int64:hsz = is (heap_sz < 0i64) : 0i64 : (is (heap_sz > 17179869184i64) : 17179869184i64 : heap_sz);
    int64:asz = is (atom_sz <= 1i64) : 1i64 : (is (atom_sz > 4096i64) : 4096i64 : atom_sz);
    int64:roff = is (raw_off < 0i64) : 0i64 : (is (raw_off > hsz) : hsz : raw_off);
    int64:max_rem = hsz - roff;
    int64:rlen = is (raw_len < 0i64) : 0i64 : (is (raw_len > max_rem) : max_rem : raw_len);
    int64:down_off = roff - (roff % asz);
    int64:hi_raw = roff + rlen;
    int64:hi_rem = hi_raw % asz;
    int64:hi_up = is (hi_rem == 0i64) : hi_raw : (hi_raw + (asz - hi_rem));
    int64:hi_clamped = is (hi_up > hsz) : hsz : hi_up;
    pass FlushSpan{ aligned_off: down_off, aligned_len: hi_clamped - down_off };
};

// 3. Render-Graph `VK_KHR_synchronization2` Automatic Hazard & Image-Layout Barrier Synthesizer.
#[derive(Copy)]
pub struct:Sync2Barrier = {
    bool:needs_barrier;
    int64:src_stage_mask;
    int64:src_access_mask;
    int64:dst_stage_mask;
    int64:dst_access_mask;
    bool:transition_layout;
};

pub func:synth_sync2_barrier = Sync2Barrier(int64:prev_stage, int64:prev_access, bool:prev_write, int64:prev_layout, int64:next_stage, int64:next_access, bool:next_write, int64:next_layout) pure never fails {
    bool:layout_changed = (prev_layout != next_layout);
    // Read-After-Read with identical image layout requires ZERO barrier!
    if ((!prev_write) && (!next_write) && (!layout_changed)) {
        pass Sync2Barrier{
            needs_barrier: false,
            src_stage_mask: 0i64,
            src_access_mask: 0i64,
            dst_stage_mask: 0i64,
            dst_access_mask: 0i64,
            transition_layout: false
        };
    }
    // Write-After-Read without layout transition requires execution dependency ONLY (`srcAccessMask = 0, dstAccessMask = 0`).
    if ((!prev_write) && next_write && (!layout_changed)) {
        pass Sync2Barrier{
            needs_barrier: true,
            src_stage_mask: prev_stage,
            src_access_mask: 0i64,
            dst_stage_mask: next_stage,
            dst_access_mask: 0i64,
            transition_layout: false
        };
    }
    // Read-After-Write, Write-After-Write, or Image Layout Transition requires full memory availability + visibility barrier.
    int64:eff_src_acc = is (prev_write) : prev_access : 0i64;
    pass Sync2Barrier{
        needs_barrier: true,
        src_stage_mask: prev_stage,
        src_access_mask: eff_src_acc,
        dst_stage_mask: next_stage,
        dst_access_mask: next_access,
        transition_layout: layout_changed
    };
};

// 4. Overflow-Free Modulo-2^64 Nitpick `D-179` / `NPKDRV03` Interface Hash Step (`0xCBF5DAE484222325`, prime `2^40 + 435`).
pub func:u64_max_val = uint64() pure never fails {
    pass ((4294967295u64 << 32u64) | 4294967295u64);
};

pub func:add_wrap_u64 = uint64(uint64:a, uint64:b) pure never fails {
    uint64:umax = raw u64_max_val();
    uint64:rem = umax - a;
    if (b > rem) {
        pass ((b - rem) - 1u64);
    }
    pass (a + b);
};

pub func:npkdrv_d179_seed = uint64() pure never fails {
    pass ((3421887204u64 << 32u64) | 2216829733u64);
};

pub func:npkdrv_d179_step = uint64(uint64:acc, uint8:ch) pure never fails {
    uint64:v = acc ^ (ch => uint64);
    uint64:lo32 = v & 4294967295u64;
    uint64:hi32 = v >> 32u64;
    uint64:p_lo = lo32 * 435u64;
    uint64:p_hi = ((hi32 * 435u64) & 4294967295u64) << 32u64;
    uint64:p_40 = (lo32 & 16777215u64) << 40u64;
    uint64:s0 = raw add_wrap_u64(p_lo, p_hi);
    pass (raw add_wrap_u64(s0, p_40));
};

pub func:nikos_proof_harness = int32() never fails {
    // 1. Valid SPIR-V 1.6 instruction (`word_cnt = 4, opcode = OpTypeFloat = 22 -> (4 << 16) | 22 = 262166`; the 4th word is the optional FP Encoding)
    if (!(raw validate_spirv_inst(119734787u32, 67072u32, 128u32, 262166u32, 16u32, 5u32, 8i64, 9i64))) { pass 1i32; }
    // Reject truncated instruction (`word_cnt = 4 > rem_words = 3`) and out-of-order section (`9 -> 7`)
    if (raw validate_spirv_inst(119734787u32, 67072u32, 128u32, 262166u32, 3u32, 5u32, 8i64, 9i64)) { pass 2i32; }
    if (raw validate_spirv_inst(119734787u32, 67072u32, 128u32, 262166u32, 16u32, 5u32, 9i64, 7i64)) { pass 3i32; }

    // 2. Vulkan 1.4 4096-byte `bufferImageGranularity` alignment (`5000 -> 8192` when linear follows optimal)
    if ((raw align_buffer_image_granularity(5000i64, 4096i64, true)) != 8192i64) { pass 4i32; }
    if ((raw align_buffer_image_granularity(5000i64, 4096i64, false)) != 5000i64) { pass 5i32; }

    // 3. `nonCoherentAtomSize = 64` flush clamping at end of 1000-byte heap (`off=950, len=30 -> aligned_off=896, aligned_len=104`)
    FlushSpan:fs = raw align_non_coherent_flush(950i64, 30i64, 64i64, 1000i64);
    if ((fs.aligned_off != 896i64) || (fs.aligned_len != 104i64)) { pass 6i32; }

    // 4. `Synchronization2` RAR elision vs WAR execution-only vs RAW memory barrier
    Sync2Barrier:b_rar = raw synth_sync2_barrier(8i64, 32i64, false, 2i64, 8i64, 32i64, false, 2i64);
    if (b_rar.needs_barrier) { pass 7i32; }
    Sync2Barrier:b_war = raw synth_sync2_barrier(8i64, 32i64, false, 2i64, 16i64, 64i64, true, 2i64);
    if ((!b_war.needs_barrier) || (b_war.src_access_mask != 0i64) || (b_war.dst_access_mask != 0i64)) { pass 8i32; }
    Sync2Barrier:b_raw = raw synth_sync2_barrier(16i64, 64i64, true, 2i64, 8i64, 32i64, false, 5i64);
    if ((!b_raw.needs_barrier) || (b_raw.src_access_mask != 64i64) || (b_raw.dst_access_mask != 32i64) || (!b_raw.transition_layout)) { pass 9i32; }

    // 5. D-179 FNV-1a exact step check (`(0xCBF5DAE484222325 ^ 0x3B) * 0x100000001B3 mod 2^64` = 0xB4E6104C8601ABFA)
    uint64:h0 = raw npkdrv_d179_seed();
    uint64:h1 = raw npkdrv_d179_step(h0, 59u8);
    if (h1 != ((3034976332u64 << 32u64) | 2248256506u64)) { pass 10i32; }

    pass 0i32;
};

func:main = int32(cstring[]:argv) {
    if (argv.len < 0i64) { exit 2i32; }
    exit (raw nikos_proof_harness());
};

// Exit codes: nitpick-libs/PLAYBOOK.md section 3 (DriverLeak = 103 is this stack's own; the PLAYBOOK assigns none).
func:failsafe = int32(Error:e) {
    pick (e) {
        (OutOfBounds)       { exit 94i32; },
        (IntOverflow)       { exit 93i32; },
        (DivByZero)         { exit 97i32; },
        (DivOverflow)       { exit 98i32; },
        (ShiftRange)        { exit 115i32; },
        (LimitViolated)     { exit 109i32; },
        (DecreasesViolated) { exit 108i32; },
        (HeapOom)           { exit 92i32; },
        (HeapBadRequest)    { exit 91i32; },
        (StackExhausted)    { exit 106i32; },
        (MachineFault)      { exit 107i32; },
        (Unreachable)       { exit 95i32; },
        (WildLeak)          { exit 96i32; },
        (DriverLeak)        { exit 103i32; },
        (*)                 { exit 99i32; }
    }
    exit 9i32;
};
```
